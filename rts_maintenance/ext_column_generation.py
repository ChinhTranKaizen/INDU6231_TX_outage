"""Column generation (price-and-branch) for the weekly configuration MILP.

The configuration model of ``configuration.py`` enumerates every crew- and
conflict-feasible outage set of every week and prices each one with a DC
dispatch LP per hour. Here the master starts from the empty set, the
singletons and the weekly sets of the EDD calendar, and a pricing problem
adds sets with negative reduced cost.

Restricted master (LP, x relaxed, z >= 0):
    min  sum_t sum_S c_tS z_tS + M * sum_{jt} a_jt
    (S1) sum_s x_js = 1                                       for all j
    (C1) sum_S z_tS = 1                                       dual mu_t
    (C2) sum_{S ni j} z_tS + a_jt - sum_{s active} x_js = 0   dual lam_jt
with c_tS = Q_t(S) - Q_t(empty). The crew (S3) and conflict (S4) rows are
implied by (C2) because every column is crew- and conflict-feasible, so the
master omits them. The artificial a_jt keeps every restricted master feasible.

Reduced cost of set S in week t (HiGHS marginals satisfy rc = c - A^T y,
checked on every master solve):
    rc_t(S) = c_tS - mu_t - sum_{j in S} lam_jt.

Exact pricing ("milp", default): one small MILP per week, the direct big-M
model of the report restricted to week t. Binary u_j marks job j out of
service; every hour of the week has its own dispatch block with (N1)-(N7),
the switch rows (N4)-(N5) on the branches of the eligible jobs, and the
crew and conflict rows (S3)-(S4) on u. The objective is
    sum_h w_h c'G_h - sum_j lam_jt u_j - Q_t(empty) - mu_t,
whose minimum is min_S rc_t(S) because, with u fixed, the dispatch block is
the fixed-topology LP Q_t(S). The MILP dual bound is a valid lower bound on
min_S rc_t(S) even when the solve stops early, so
    z_RMP + sum_t min(0, dual bound_t)
is a valid Lagrangian lower bound at every iteration. The returned set is
re-priced with the LP oracle before it enters the master. Further sets per
week come from no-good cuts.

Alternative ("bnb"): set-enumeration branch and bound in which a node
(A, F) is bounded by the dispatch LP with the branches of A out and the DC
flow law dropped on the branches of F. That bound is valid but weak on this
network (a free branch acts as a perfect phase shifter), so the search prices
almost every set; we keep it as a recorded negative result.

After column generation we solve the integer master over the generated
columns (price-and-branch). If its value UB exceeds the LP bound LB, we
generate every set with rc < UB - LB (no-good loop on the pricing MILP) and
resolve: a set outside that pool cannot appear in a solution better than
UB, so the second integer solve is a proven optimum.
"""
import argparse
import itertools
import json
import time
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, linprog, milp
from scipy.sparse import block_diag, coo_matrix, csr_matrix, hstack, vstack

from .heuristics import construct
from .io import read_csv, write_csv, write_json
from .scheduling import ScheduleModel, angle_bounds

OUT = Path("results/extensions/column_generation")
RC_TOL = 0.05       # USD; a set enters only if its exact reduced cost is below -RC_TOL
ART_COST = 1e5      # kUSD per unit of artificial coverage


class Calendar(ScheduleModel):
    """Calendar data, dispatch oracle and replay of the parent, no objective."""
    def build_separable(self, screening):
        pass

    def __init__(self, *args, **kwargs):
        super().__init__(*args, network=False, **kwargs)
        self.configurations = []  # construct() reads this table only for network_greedy


class ColumnGeneration:
    def __init__(self, instance, processed="data/processed", full_hour_pricing=False, pricing="milp",
                 per_week=3, pricing_time_limit=300, log=print):
        started = time.perf_counter()
        self.instance = Path(instance)
        self.m = Calendar(instance, processed, None, full_hour_pricing=full_hour_pricing)
        m = self.m
        self.log, self.pricing, self.per_week = log, pricing, per_week
        self.pricing_time_limit = pricing_time_limit
        self.full_hour_pricing = full_hour_pricing
        self.scale = m.scale
        self.weeks = m.weeks
        self.eligible = {t: [i for i in range(len(m.jobs)) if m.active_starts[(i, t)]] for t in self.weeks}
        self.hours = {t: [(int(r["hour_index"]), int(r["weight_hours"])) for r in m.reps if int(r["week"]) == t]
                      for t in self.weeks}
        self.base = {t: sum(w * m.baseline_dispatch(h)["objective_usd_per_hour"] for h, w in self.hours[t])
                     for t in self.weeks}
        # Proxy pricing for full-hour runs: the 3 weighted representative hours of each week.
        reps = read_csv(Path(processed) / "representative_hours.csv")
        self.proxy_hours = {t: [(int(r["hour_index"]), int(r["weight_hours"])) for r in reps if int(r["week"]) == t]
                            for t in self.weeks}
        self.proxy_base = {t: sum(w * m.baseline_dispatch(h)["objective_usd_per_hour"] for h, w in self.proxy_hours[t])
                           for t in self.weeks}
        self.baseline_lps = len(m.oracle_cache)
        self.cost_cache = {}      # (t, frozenset jobs) -> USD above Q_t(empty), inf if infeasible
        self.bound_cache = {}     # (t, A, F) -> relaxed USD above Q_t(empty)   (bnb only)
        self.week_milps = {}      # t -> static MILP data
        self.exact_lps = 0
        self.relaxed_lps = 0
        self.milp_stats = {k: {"solves": 0, "nodes": 0, "seconds": 0.0} for k in ("exact", "proxy")}
        self.max_pricing_mismatch = 0.0
        self.big_m = {r["branch_id"]: float(r["big_m_mw"]) for r in read_csv(self.instance / "branch_big_m.csv")}
        self.angle = angle_bounds(m.d.branches, m.branch_job, m.d.nn)
        self.columns = {t: [] for t in self.weeks}   # list of (frozenset, cost_usd)
        self.column_set = set()
        self.setup_seconds = time.perf_counter() - started

    # ---------- feasibility and pricing oracles ----------
    def calendar_ok(self, t, jobs):
        m = self.m
        use = Counter()
        for i in jobs:
            use[m.jobs[i]["crew_area"]] += m.jobs[i]["crew_demand"]
        if any(v > m.crews[(a, t)] for a, v in use.items()):
            return False
        ids = {m.jobs[i]["job_id"] for i in jobs}
        return not any(p["job_1"] in ids and p["job_2"] in ids for p in m.conflicts)

    def branches(self, jobs):
        return tuple(sorted(self.m.jobs[i]["branch_id"] for i in jobs))

    def cost(self, t, jobs):
        """Exact c_t(S) = Q_t(S) - Q_t(empty) in USD, via the parent's cached dispatch LP."""
        key = (t, frozenset(jobs))
        if key not in self.cost_cache:
            total = 0.0
            outages = self.branches(jobs)
            for h, w in self.hours[t]:
                before = len(self.m.oracle_cache)
                try:
                    total += w * self.m.dispatch(h, outages)["objective_usd_per_hour"]
                except RuntimeError as exc:
                    if "infeasible" not in str(exc).lower():
                        raise
                    total = np.inf
                    self.exact_lps += 1
                    break
                self.exact_lps += len(self.m.oracle_cache) - before
            self.cost_cache[key] = total - self.base[t] if np.isfinite(total) else np.inf
        return self.cost_cache[key]

    # ---------- exact pricing: weekly big-M MILP ----------
    def week_milp(self, t, proxy=False):
        if (t, proxy) in self.week_milps:
            return self.week_milps[(t, proxy)]
        hours = self.proxy_hours[t] if proxy else self.hours[t]
        d, m = self.m.d, self.m
        E = self.eligible[t]
        names = [m.jobs[i]["branch_id"] for i in E]
        index = {b["branch_id"]: (ell, b) for ell, b in enumerate(d.branches)}
        base = d.matrix(set(names))           # KVL rows dropped for the switchable branches
        nh, nv, nu = len(hours), d.nvars, len(E)
        n = nh * nv + nu
        eq = hstack([block_diag([base] * nh, format="csr"), csr_matrix((nh * base.shape[0], nu))]).tocsr()
        rhs = np.concatenate([np.r_[d.demand[h], np.zeros(base.shape[0] - d.nn)] for h, _ in hours])
        rows, cols, vals, ub = [], [], [], []
        r = 0
        for q in range(nh):
            off = q * nv
            for k, name in enumerate(names):
                ell, br = index[name]
                fo = off + d.flow_offset + ell
                ao, ar = off + d.angle_offset + int(br["from_index"]), off + d.angle_offset + int(br["to_index"])
                b, rating, big_m = float(br["b_mw_per_rad"]), float(br["rating_mw"]), self.big_m[name]
                u = nh * nv + k
                for entries, rhs_value in (([(fo, 1), (ao, -b), (ar, b), (u, -big_m)], 0.0),     # (N5)
                                           ([(fo, -1), (ao, b), (ar, -b), (u, -big_m)], 0.0),
                                           ([(fo, 1), (u, rating)], rating),                     # (N4)
                                           ([(fo, -1), (u, rating)], rating)):
                    for c, v in entries:
                        rows.append(r); cols.append(c); vals.append(v)
                    ub.append(rhs_value)
                    r += 1
        for area in (1, 2, 3):                                                                   # (S3)
            members = [(k, i) for k, i in enumerate(E) if m.jobs[i]["crew_area"] == area]
            if members:
                for k, i in members:
                    rows.append(r); cols.append(nh * nv + k); vals.append(m.jobs[i]["crew_demand"])
                ub.append(m.crews[(area, t)])
                r += 1
        pos = {m.jobs[i]["job_id"]: k for k, i in enumerate(E)}
        for p in m.conflicts:                                                                    # (S4)
            if p["job_1"] in pos and p["job_2"] in pos:
                rows += [r, r]; cols += [nh * nv + pos[p["job_1"]], nh * nv + pos[p["job_2"]]]; vals += [1, 1]
                ub.append(1)
                r += 1
        ineq = coo_matrix((vals, (rows, cols)), shape=(r, n)).tocsr()
        lower, upper, cost = np.zeros(n), np.zeros(n), np.zeros(n)
        for q, (h, w) in enumerate(hours):
            off = q * nv
            bnd = d.bounds(h, (), False)
            lower[off:off + nv] = [-np.inf if lo is None else lo for lo, _ in bnd]
            upper[off:off + nv] = [np.inf if hi is None else hi for _, hi in bnd]
            lower[off + d.angle_offset:off + d.shed_offset] = -self.angle                       # (N7)
            upper[off + d.angle_offset:off + d.shed_offset] = self.angle
            cost[off:off + nv] = w * d.objective
        upper[nh * nv:] = 1
        integrality = np.r_[np.zeros(nh * nv, dtype=np.int32), np.ones(nu, dtype=np.int32)]
        data = dict(eq=eq, rhs=rhs, ineq=ineq, ub=np.array(ub, dtype=float), lower=lower, upper=upper,
                    cost=cost, integrality=integrality, u0=nh * nv, E=E)
        self.week_milps[(t, proxy)] = data
        return data

    def price_week_milp(self, t, mu, lam, threshold, max_sets, proxy=False):
        """Exact minimum of rc_t(S) by MILP, then further sets by no-good cuts.

        Returns (lower bound on min rc, {set: exact rc} for sets with rc < threshold, MILP solves).
        With proxy=True the MILP prices the representative hours only: a heuristic that proposes
        sets, each re-priced exactly on the objective hours; its bound is then not valid (None).
        """
        W = self.week_milp(t, proxy)
        c = W["cost"].copy()
        u0, E = W["u0"], W["E"]
        c[u0:] = [-lam.get(i, 0.0) for i in E]
        const = -(self.proxy_base[t] if proxy else self.base[t]) - mu
        cons = [LinearConstraint(W["eq"], W["rhs"], W["rhs"]), LinearConstraint(W["ineq"], -np.inf, W["ub"])]
        cuts = []
        found, bound, solves = {}, None, 0
        # A proxy proposal may price above zero on the objective hours; cap the proxy loop per week.
        max_solves = 2 * max_sets if proxy else np.inf
        while len(found) < max_sets and solves < max_solves:
            extra = []
            if cuts:
                rows = np.array([cut[0] for cut in cuts])
                full = csr_matrix((len(cuts), len(c)))
                full = hstack([full[:, :u0], csr_matrix(rows)]).tocsr()
                extra = [LinearConstraint(full, np.array([cut[1] for cut in cuts]), np.inf)]
            started = time.perf_counter()
            res = milp(c, integrality=W["integrality"], bounds=Bounds(W["lower"], W["upper"]),
                       constraints=cons + extra,
                       options={"time_limit": float(self.pricing_time_limit), "mip_rel_gap": 1e-9})
            elapsed = time.perf_counter() - started
            solves += 1
            key = "proxy" if proxy else "exact"
            self.milp_stats[key]["solves"] += 1
            self.milp_stats[key]["seconds"] += elapsed
            self.milp_stats[key]["nodes"] += int(getattr(res, "mip_node_count", 0) or 0)
            dual = getattr(res, "mip_dual_bound", None)
            if res.x is None:
                if bound is None:
                    if res.status != 2:
                        raise RuntimeError(f"Pricing MILP for week {t} returned no solution: {res.message}")
                    bound = np.inf
                break
            lb = (dual if dual is not None and np.isfinite(dual) else res.fun) + const
            if bound is None:
                bound = lb
                if res.status != 0:
                    self.log(f"week {t}: pricing MILP stopped with status {res.status}; using its dual bound")
            u = res.x[u0:]
            S = frozenset(i for i, v in zip(E, u) if v > 0.5)
            rc = self.cost(t, S) - mu - sum(lam.get(i, 0.0) for i in S)
            if not proxy:
                self.max_pricing_mismatch = max(self.max_pricing_mismatch, abs(rc - (res.fun + const)))
            if rc < threshold:
                found[S] = rc
            if res.fun + const >= threshold:
                break
            # No-good cut: sum_{j in S} (1 - u_j) + sum_{j not in S} u_j >= 1.
            coef = np.array([-1.0 if i in S else 1.0 for i in E])
            cuts.append((coef, 1.0 - len(S)))
        return (None if proxy else bound), found, solves

    # ---------- alternative pricing: branch and bound on a KVL-dropped relaxation ----------
    def relaxed(self, t, out, free):
        """Lower bound on c_t(out u T) for every T within free: DC flow law dropped on free branches."""
        key = (t, frozenset(out), frozenset(free))
        if key in self.bound_cache:
            return self.bound_cache[key]
        if not free:
            value = self.cost(t, out)
        else:
            d = self.m.d
            out_b, free_b = set(self.branches(out)), set(self.branches(free))
            matrix = d.matrix(out_b | free_b)
            total = 0.0
            for h, w in self.hours[t]:
                rhs = np.r_[d.demand[h], np.zeros(matrix.shape[0] - d.nn)]
                res = linprog(d.objective, A_eq=matrix, b_eq=rhs, bounds=d.bounds(h, out_b, False), method="highs")
                self.relaxed_lps += 1
                if res.status == 2:
                    total = np.inf
                    break
                if not res.success:
                    raise RuntimeError(f"Relaxed dispatch failed at hour {h}: {res.message}")
                total += w * res.fun
            value = total - self.base[t] if np.isfinite(total) else np.inf
        self.bound_cache[key] = value
        return value

    def price_week_bnb(self, t, mu, lam, threshold, max_sets=None):
        free0 = sorted(self.eligible[t], key=lambda i: -lam.get(i, 0.0))
        best, found = np.inf, {}
        for (tt, S), c in list(self.cost_cache.items()):
            if tt == t and np.isfinite(c):
                rc = c - mu - sum(lam.get(i, 0.0) for i in S)
                best = min(best, rc)
                if rc < threshold:
                    found[S] = rc
        stack, seen, nodes = [(frozenset(), tuple(free0))], set(), 0
        while stack:
            A, F = stack.pop()
            nodes += 1
            base_dual = mu + sum(lam.get(i, 0.0) for i in A)
            cutoff = (threshold if threshold > 0 else min(best, threshold)) - 1e-3
            if F and self.relaxed(t, A, F) - base_dual - sum(max(lam.get(i, 0.0), 0.0) for i in F) >= cutoff:
                continue
            if A not in seen:
                seen.add(A)
                rc = self.cost(t, A) - base_dual
                best = min(best, rc)
                if rc < threshold:
                    found[A] = rc
            if not F:
                continue
            j, rest = F[0], F[1:]
            stack.append((A, rest))
            inc = A | {j}
            if self.calendar_ok(t, inc):
                stack.append((inc, tuple(k for k in rest if self.calendar_ok(t, inc | {k}))))
        return best, found, nodes

    def price(self, t, mu, lam, threshold, max_sets, proxy=False):
        if self.pricing == "milp":
            return self.price_week_milp(t, mu, lam, threshold, max_sets, proxy)
        return self.price_week_bnb(t, mu, lam, threshold, max_sets)

    def add_column(self, t, jobs):
        jobs = frozenset(jobs)
        if (t, jobs) in self.column_set:
            return False
        c = self.cost(t, jobs)
        if not np.isfinite(c):
            return False
        self.column_set.add((t, jobs))
        self.columns[t].append((jobs, c))
        return True

    # ---------- master problems ----------
    def build_master(self):
        m = self.m
        nx = m.nx
        cols = [(t, S, c) for t in self.weeks for S, c in self.columns[t]]
        links = [(i, t) for t in self.weeks for i in self.eligible[t]]
        link_row = {key: k for k, key in enumerate(links)}
        nz, na = len(cols), len(links)
        rows, cidx, vals = [], [], []
        for k, (j, _) in enumerate(m.starts):                                  # (S1)
            rows.append(j); cidx.append(k); vals.append(1.0)
        conv0 = len(m.jobs)
        week_row = {t: conv0 + n for n, t in enumerate(self.weeks)}           # (C1)
        link0 = conv0 + len(self.weeks)                                       # (C2)
        for k, (t, S, _) in enumerate(cols):
            rows.append(week_row[t]); cidx.append(nx + k); vals.append(1.0)
            for i in S:
                rows.append(link0 + link_row[(i, t)]); cidx.append(nx + k); vals.append(1.0)
        for (i, t), q in link_row.items():
            for k in m.active_starts[(i, t)]:
                rows.append(link0 + q); cidx.append(k); vals.append(-1.0)
            rows.append(link0 + q); cidx.append(nx + nz + q); vals.append(1.0)
        nrow = link0 + na
        A = coo_matrix((vals, (rows, cidx)), shape=(nrow, nx + nz + na)).tocsr()
        b = np.r_[np.ones(len(m.jobs)), np.ones(len(self.weeks)), np.zeros(na)]
        c = np.r_[np.zeros(nx), np.array([cc for _, _, cc in cols]) / self.scale, np.full(na, ART_COST)]
        return dict(A=A, b=b, c=c, cols=cols, nx=nx, nz=nz, na=na, week_row=week_row, link_row=link_row, link0=link0)

    def solve_master_lp(self):
        M = self.build_master()
        ub = np.r_[np.ones(M["nx"]), np.full(M["nz"] + M["na"], np.inf)]
        res = linprog(M["c"], A_eq=M["A"], b_eq=M["b"], bounds=list(zip(np.zeros(len(ub)), ub)), method="highs")
        if not res.success:
            raise RuntimeError(f"Restricted master failed: {res.message}")
        y = res.eqlin.marginals
        # HiGHS marginals give rc = c - A^T y; z and a have no upper bound, so their rc must be >= 0.
        rc = M["c"] - M["A"].T @ y
        if rc[M["nx"]:].min(initial=0) < -1e-7:
            raise RuntimeError(f"Dual sign check failed: min rc of z/a = {rc[M['nx']:].min()}")
        mu = {t: y[M["week_row"][t]] * self.scale for t in self.weeks}
        lam = {t: {i: y[M["link0"] + M["link_row"][(i, t)]] * self.scale for i in self.eligible[t]}
               for t in self.weeks}
        art = float(res.x[M["nx"] + M["nz"]:].sum())
        return res.fun * self.scale, mu, lam, art

    def solve_master_ip(self, time_limit=600):
        M = self.build_master()
        nvar = len(M["c"])
        integrality = np.r_[np.ones(M["nx"], dtype=np.int32), np.zeros(nvar - M["nx"], dtype=np.int32)]
        upper = np.r_[np.ones(M["nx"]), np.ones(M["nz"]), np.zeros(M["na"])]   # artificials off
        started = time.perf_counter()
        res = milp(M["c"], integrality=integrality, bounds=Bounds(np.zeros(nvar), upper),
                   constraints=LinearConstraint(M["A"], M["b"], M["b"]),
                   options={"time_limit": float(time_limit), "mip_rel_gap": 1e-9})
        seconds = time.perf_counter() - started
        if res.x is None:
            return None, None, seconds, res
        m = self.m
        starts = {m.jobs[j]["job_id"]: t for k, (j, t) in enumerate(m.starts) if res.x[k] > 0.5}
        return res.fun * self.scale, starts, seconds, res

    # ---------- driver ----------
    def initial_columns(self):
        for t in self.weeks:
            self.add_column(t, ())
            for i in self.eligible[t]:
                if self.calendar_ok(t, {i}):
                    self.add_column(t, {i})
        starts, _ = construct(self.m, "edd", {})
        if starts is not None:
            for t in self.weeks:
                active = {i for i, j in enumerate(self.m.jobs)
                          if starts[j["job_id"]] <= t < starts[j["job_id"]] + j["duration_weeks"]}
                self.add_column(t, active)
        return starts

    def counters(self):
        return {"exact_lps": self.exact_lps, "relaxed_lps": self.relaxed_lps,
                "exact_pricing_milps": self.milp_stats["exact"]["solves"],
                "exact_pricing_milp_seconds": self.milp_stats["exact"]["seconds"],
                "exact_pricing_milp_nodes": self.milp_stats["exact"]["nodes"],
                "proxy_pricing_milps": self.milp_stats["proxy"]["solves"],
                "proxy_pricing_milp_seconds": self.milp_stats["proxy"]["seconds"],
                "sets_priced": len(self.cost_cache),
                "columns": sum(len(v) for v in self.columns.values())}

    def run(self, max_iter=200, ip_time_limit=600, time_budget=None):
        """time_budget (s): once exceeded, run one exact pricing round for a valid bound and stop;
        an exact round that ends past the budget also stops the loop."""
        t0 = time.perf_counter()
        self.initial_columns()
        initial = sum(len(v) for v in self.columns.values())
        history, best_bound = [], -np.inf
        # Full-hour runs price with the representative-hour proxy first and switch to the exact
        # full-hour MILP only when the proxy finds nothing; any exact round that adds columns
        # hands control back to the proxy.
        use_proxy = self.full_hour_pricing and self.pricing == "milp"
        exact_sets = 1 if self.full_hour_pricing else self.per_week
        truncated = False
        for it in range(1, max_iter + 1):
            over = time_budget is not None and time.perf_counter() - t0 > time_budget
            if over:
                use_proxy = False
            z, mu, lam, art = self.solve_master_lp()
            for stage in (("proxy", "exact") if use_proxy else ("exact",)):
                total_min, added = 0.0, 0
                for t in self.weeks:
                    proxy = stage == "proxy"
                    bound, found, _ = self.price(t, mu[t], lam[t], -RC_TOL,
                                                 self.per_week if proxy else exact_sets, proxy)
                    total_min += min(bound, 0.0) if bound is not None else 0.0
                    new = {S: rc for S, rc in found.items() if (t, S) not in self.column_set}
                    for S, _ in sorted(new.items(), key=lambda kv: kv[1])[:self.per_week]:
                        added += self.add_column(t, S)
                if added:
                    break
            lagrange = z + total_min if art < 1e-9 and stage == "exact" else None
            if lagrange is not None:
                best_bound = max(best_bound, lagrange)
            rec = dict(iteration=it, stage=stage, master_lp_usd=z, artificial=art,
                       min_rc_bound_sum_usd=total_min if stage == "exact" else None,
                       lagrangian_bound_usd=lagrange, columns_added=added,
                       seconds=time.perf_counter() - t0, **self.counters())
            history.append(rec)
            self.log(json.dumps({k: (round(v, 2) if isinstance(v, float) else v) for k, v in rec.items()}))
            if added == 0:
                break
            if time_budget is not None and stage == "exact" and time.perf_counter() - t0 > time_budget:
                truncated = True
                break
        z_lp, mu, lam, art = self.solve_master_lp()
        if art > 1e-9:
            raise RuntimeError("Master LP still uses artificial coverage after column generation")
        # Valid lower bound on the full configuration LP: the last pricing round certified that no
        # set has rc below the summed MILP dual bounds.
        lp_lower = max(best_bound, history[-1]["lagrangian_bound_usd"] or -np.inf)
        cg = dict(seconds=time.perf_counter() - t0, **self.counters())
        ub, starts, ip_sec, res = self.solve_master_ip(ip_time_limit)
        result = {"initial_columns": initial, "iterations": len(history), "master_lp_usd": z_lp,
                  "truncated_by_time_budget": truncated, "time_budget_seconds": time_budget,
                  "lp_lower_bound_usd": lp_lower, "cg": cg,
                  "price_and_branch_usd": ub, "price_and_branch_starts": starts,
                  "ip_seconds": ip_sec, "ip_status": int(res.status),
                  "ip_nodes": int(getattr(res, "mip_node_count", 0) or 0),
                  "price_and_branch_gap_usd": None if ub is None else ub - lp_lower,
                  "price_and_branch_relative_gap": None if ub is None else (ub - lp_lower) / abs(ub),
                  "history": history}
        if ub is not None and ub - lp_lower > 0.05 and not self.full_hour_pricing:
            # Completion: every set with rc < UB - LB, after which the integer master is proven optimal.
            # The threshold must use the bound of the final duals (mu, lam), not an earlier round's:
            # any calendar below UB has rc_t(S_t) < UB - z_RMP - sum_{t' != t} min(0, beta_t').
            t1 = time.perf_counter()
            gap = ub - history[-1]["lagrangian_bound_usd"]
            extra = 0
            for t in self.weeks:
                _, found, _ = self.price(t, mu[t], lam[t], gap, max_sets=10 ** 6)
                for S in found:
                    extra += self.add_column(t, S)
            ub2, starts2, _, res2 = self.solve_master_ip(ip_time_limit)
            result.update(completion_columns_added=extra, completion_seconds=time.perf_counter() - t1,
                          proven_optimum_usd=ub2, proven_optimum_starts=starts2, completion_ip_status=int(res2.status))
        else:
            result.update(completion_columns_added=0, completion_seconds=0.0,
                          proven_optimum_usd=ub, proven_optimum_starts=starts)
        result.update(total=dict(seconds=time.perf_counter() - t0, **self.counters()),
                      setup_seconds=self.setup_seconds, baseline_lps=self.baseline_lps,
                      max_pricing_milp_vs_lp_mismatch_usd=self.max_pricing_mismatch)
        return result


def full_enumeration_size(cg):
    """Crew- and conflict-feasible subsets over all weeks: what full enumeration must price."""
    total = 0
    for t in cg.weeks:
        E = cg.eligible[t]
        for bits in itertools.product((0, 1), repeat=len(E)):
            total += cg.calendar_ok(t, [i for i, b in zip(E, bits) if b])
    return total


def run_case(name, full_hour_pricing=False, reference=None, pricing="milp", log=print,
             time_budget=None, pricing_time_limit=300):
    instance = Path("data/instances") / name
    cg = ColumnGeneration(instance, full_hour_pricing=full_hour_pricing, pricing=pricing, log=log,
                          pricing_time_limit=pricing_time_limit)
    hours_per_week = len(next(iter(cg.hours.values())))
    out = cg.run(time_budget=time_budget)
    starts = out["proven_optimum_starts"]
    replay = cg.m.evaluate(starts, full_hours=full_hour_pricing)   # the hours the objective prices
    year = cg.m.evaluate(starts, full_hours=True)
    if abs(replay["incremental_cost_usd"] - out["proven_optimum_usd"]) > 0.05:
        raise RuntimeError("Column-generation objective disagrees with the fixed-outage replay")
    candidate_sets = full_enumeration_size(cg)
    row = {"instance": name, "pricing": pricing, "pricing_milp_time_limit_seconds": pricing_time_limit,
           "pricing_hours": "all_8736" if full_hour_pricing else "representative_3_per_week",
           "hours_per_week": hours_per_week, "weeks": len(cg.weeks),
           "crew_conflict_feasible_sets": candidate_sets,
           "full_enumeration_lps": candidate_sets * hours_per_week,
           "replay_objective_hours_usd": replay["incremental_cost_usd"],
           "replay_full_year_usd": year["incremental_cost_usd"], "replay_network_feasible": year["network_feasible"],
           "replay_shed_mwh": year["shed_mwh"], "reference_optimum_usd": reference,
           "matches_reference": None if reference is None else abs(out["proven_optimum_usd"] - reference) <= 0.05}
    row.update({k: v for k, v in out.items() if k != "history"})
    return row, out["history"]


REFERENCES = {
    # representative hours: results/core10_configuration/solver.json, results/sensitivity/summary.json
    ("s42_j10_k2_narrow", False): -147705.57612631284,
    ("s42_j10_k2_wide", False): -268975.9734861578,
    # all 8,736 hours: results/sensitivity_full_hour/summary.json
    ("s42_j10_k2_narrow", True): 57070.79111175332,
}


def finalize_summary(output=OUT):
    """Mark which rows carry a proven optimum: zero gap, or the completion step ran."""
    path = Path(output) / "summary.json"
    summary = json.loads(path.read_text())
    for r in summary["rows"]:
        r["proven_optimal"] = bool(r["price_and_branch_gap_usd"] is not None and
                                   (r["price_and_branch_gap_usd"] <= 0.05 or "completion_ip_status" in r))
        r["dispatch_lps_including_baseline"] = r["total"]["exact_lps"] + r["baseline_lps"] + r["total"]["relaxed_lps"]
    write_json(path, summary)


def relaxation_diagnostic(name="s42_j10_k2_narrow", output=OUT):
    """Root bound of the KVL-dropped relaxation against single-outage costs, per week (representative hours)."""
    cg = ColumnGeneration(Path("data/instances") / name, log=lambda s: None)
    rows = []
    for t in cg.weeks:
        E = cg.eligible[t]
        singles = {cg.m.jobs[i]["branch_id"]: cg.cost(t, {i}) for i in E}
        rows.append({"week": t, "eligible_jobs": len(E), "min_single_outage_usd": min(singles.values()),
                     "kvl_dropped_root_bound_usd": cg.relaxed(t, (), E), "single_outage_usd": singles})
    path = Path(output) / "summary.json"
    summary = json.loads(path.read_text()) if path.exists() else {"rows": []}
    summary["kvl_relaxation_diagnostic"] = {"instance": name, "hours": "representative_3_per_week", "weeks": rows}
    write_json(path, summary)
    return rows


BUDGETS = {("s42_j10_k2_wide", True): (720, 60)}   # (CG time budget s, pricing MILP limit s)


def main(cases=None, output=OUT):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    default = cases is None
    cases = cases or [("s42_j10_k2_narrow", False, "milp"), ("s42_j10_k2_narrow", False, "bnb"),
                      ("s42_j10_k2_wide", False, "milp"), ("s42_j10_k2_narrow", True, "milp"),
                      ("s42_j10_k2_wide", True, "milp")]
    summary_path = output / "summary.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {"rows": []}
    for name, full, pricing in cases:
        label = f"{name}_{'full_hour' if full else 'representative'}_{pricing}"
        print(f"== {label}", flush=True)
        # Wide full-hour: one exact full-hour round costs about 25 x 70 s, so we cap the run.
        budget, limit = BUDGETS.get((name, full), (None, 300))
        row, history = run_case(name, full, REFERENCES.get((name, full)), pricing,
                                log=lambda s: print(s, flush=True), time_budget=budget, pricing_time_limit=limit)
        write_csv(output / f"{label}_history.csv", history)
        write_csv(output / f"{label}_calendar.csv",
                  [{"job_id": k, "start_week": v} for k, v in sorted(row["proven_optimum_starts"].items())])
        summary["rows"] = [r for r in summary["rows"] if r.get("label") != label] + [dict(row, label=label)]
        summary["note"] = ("USD above the intact network. pricing_hours names the hours in the objective: "
                           "3 weighted representative hours per week, or all 8,736 hours. exact_lps counts "
                           "one-hour fixed-topology dispatch LPs; full_enumeration_lps = feasible sets x hours per week.")
        write_json(summary_path, summary)
        print(json.dumps({k: v for k, v in row.items() if not k.endswith("starts")}, default=str), flush=True)
    if default:
        relaxation_diagnostic(output=output)
    finalize_summary(output)
    return json.loads(summary_path.read_text())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", action="append",
                        help="instance[:full][:bnb], e.g. s42_j10_k2_wide:full; default runs all five cases")
    args = parser.parse_args()
    cases = None
    if args.case:
        cases = [(c.split(":")[0], ":full" in c, "bnb" if ":bnb" in c else "milp") for c in args.case]
    main(cases)
