"""Joint generator and transmission maintenance in the weekly configuration framework.

Extension of the core 10-job case (s42_j10_k2_narrow) in the spirit of
Marwali and Shahidehpour (1998): six synthetic generator overhauls share the
calendar with the ten branch jobs. A weekly configuration is the pair
(branch set, unit set); its price Q_t(B, U) is the representative-hour DC
dispatch with the branches in B open and the units in U at zero availability.

Generator jobs use their own crew pool (one generator crew per area per week),
separate from the branch crews of the instance. Units are drawn with
numpy.random.default_rng(42): per area one ~155 MW steam unit and one
350-400 MW unit (CC, coal steam or nuclear).

Plans compared (all optimized on representative hours, replayed on all 8,736 h):
  joint             one configuration MILP over (B, U) pairs
  gen_first_copper  units first on a copper-plate merit order, then branches given units
  gen_first_intact  units first on the network with every branch in service, then branches
  tx_first          branches first with every unit available (the core model), then units

Run: python -m rts_maintenance.ext_generator_maintenance [--full-hour-pricing]
"""
import argparse
import itertools
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import scipy
from scipy.optimize import Bounds, LinearConstraint, linprog, milp
from scipy.sparse import coo_matrix

from .io import digest, read_csv, write_csv, write_json
from .power import Dispatch
from .synthesize import validate_instance

GEN = "GEN:"
SEED = 42
INSTANCE = "data/instances/s42_j10_k2_narrow"
OUTPUT = "results/extensions/generator_maintenance"
THERMAL = ("STEAM", "CC", "NUCLEAR")


class UnitOutageDispatch(Dispatch):
    """Dispatch whose outage tokens may name units ("GEN:<id>") as well as branches."""

    def __init__(self, processed="data/processed"):
        super().__init__(processed)
        self.gen_index = {g["generator_id"]: i for i, g in enumerate(self.generators)}
        self.lp_solves = 0
        self.track = []  # generator indices whose output each solve reports

    def split(self, outages):
        units = sorted(o[len(GEN):] for o in outages if o.startswith(GEN))
        branches = frozenset(o for o in outages if not o.startswith(GEN))
        return branches, [self.gen_index[u] for u in units]

    def solve(self, hour, outages=(), allow_shedding=False):
        branches, units = self.split(outages)
        matrix = self.matrix(branches)
        bounds = self.bounds(hour, branches, allow_shedding)
        for g in units:
            bounds[g] = (0, 0)  # unit on maintenance: zero availability
        rhs = np.r_[self.demand[hour], np.zeros(matrix.shape[0] - self.nn)]
        result = linprog(self.objective, A_eq=matrix, b_eq=rhs, bounds=bounds, method="highs")
        self.lp_solves += 1
        if not result.success:
            raise RuntimeError(f"Dispatch LP infeasible or failed at hour {hour}: {result.message}")
        out = self.summarize(hour, branches, result, matrix, rhs)
        out["max_outaged_unit_mw"] = float(max((result.x[g] for g in units), default=0.0))
        out["tracked_mw"] = result.x[self.track].copy()
        if out["max_outaged_unit_mw"] > 1e-6:
            raise RuntimeError("Unit on maintenance produced power")
        return out

    def copper_plate(self, hour, units=()):
        """Merit-order cost with no network: lossless single bus, no shedding."""
        cap = self.capacity[hour].copy()
        cap[list(units)] = 0
        need = float(self.demand[hour].sum())
        order = np.argsort(self.costs, kind="stable")
        cum = np.cumsum(cap[order])
        if cum[-1] < need - 1e-6:
            raise RuntimeError(f"Copper-plate infeasible at hour {hour}")
        take = np.minimum(cap[order], np.maximum(need - np.r_[0, cum[:-1]], 0))
        return float(self.costs[order] @ take)


def generator_jobs(processed="data/processed", seed=SEED, first_week=5, last_week=17):
    """Six synthetic overhauls: two units per area, one ~155 MW and one 350-400 MW."""
    rng = np.random.default_rng(seed)
    gens = read_csv(Path(processed) / "generators.csv")
    jobs = []
    for area in (1, 2, 3):
        pool = [g for g in gens if g["unit_type"] in THERMAL and float(g["nameplate_mw"]) >= 150
                and g["bus_id"].startswith(str(area))]
        small = sorted((g for g in pool if float(g["nameplate_mw"]) < 300), key=lambda g: g["generator_id"])
        large = sorted((g for g in pool if float(g["nameplate_mw"]) >= 300), key=lambda g: g["generator_id"])
        for group in (small, large):
            g = group[int(rng.integers(len(group)))]
            duration = int(rng.integers(2, 4))                    # 2 or 3 weeks
            release = int(rng.integers(first_week, 12))           # weeks 5..11
            slack = int(rng.integers(2, 5))                       # 2..4 spare weeks
            deadline = min(last_week, release + duration - 1 + slack)
            jobs.append({"job_id": f"G{len(jobs) + 1:02d}", "branch_id": GEN + g["generator_id"],
                         "generator_id": g["generator_id"], "unit_type": g["unit_type"],
                         "nameplate_mw": float(g["nameplate_mw"]),
                         "marginal_cost_usd_per_mwh": float(g["marginal_cost_usd_per_mwh"]),
                         "area": area, "crew_area": f"G{area}", "crew_demand": 1, "kind": "generator",
                         "duration_weeks": duration, "release_week": release, "deadline_week": deadline})
    return jobs


def colocated_jobs(processed="data/processed", instance=INSTANCE, seed=SEED):
    """Stress variant: same six durations and windows, units moved next to the maintained branches.

    Per area we rank thermal units of at least 150 MW by bus hops to the nearest endpoint of
    that area's maintained branches, then by larger nameplate, then by id, and keep the top two.
    """
    base = generator_jobs(processed, seed)
    gens = {g["generator_id"]: g for g in read_csv(Path(processed) / "generators.csv")}
    branches = read_csv(Path(processed) / "branches.csv")
    adj = defaultdict(set)
    for b in branches:
        adj[b["from_bus"]].add(b["to_bus"])
        adj[b["to_bus"]].add(b["from_bus"])
    by_id = {b["branch_id"]: b for b in branches}
    tx = read_csv(Path(instance) / "jobs.csv")
    jobs = []
    for area in (1, 2, 3):
        ends = {by_id[j["branch_id"]][k] for j in tx if int(j["crew_area"]) == area for k in ("from_bus", "to_bus")}
        hops, frontier, k = {b: 0 for b in ends}, set(ends), 0
        while frontier:
            k += 1
            frontier = {n for b in frontier for n in adj[b] if n not in hops}
            hops.update({n: k for n in frontier})
        pool = [g for g in gens.values() if g["unit_type"] in THERMAL and float(g["nameplate_mw"]) >= 150
                and g["bus_id"].startswith(str(area))]
        pool.sort(key=lambda g: (hops[g["bus_id"]], -float(g["nameplate_mw"]), g["generator_id"]))
        for slot, g in zip([j for j in base if j["area"] == area], pool[:2]):
            job = dict(slot)
            job.update(branch_id=GEN + g["generator_id"], generator_id=g["generator_id"], unit_type=g["unit_type"],
                       nameplate_mw=float(g["nameplate_mw"]),
                       marginal_cost_usd_per_mwh=float(g["marginal_cost_usd_per_mwh"]),
                       hops_to_maintained_branch=hops[g["bus_id"]])
            jobs.append(job)
    return jobs


class JointModel:
    """Configuration pricing over (branch set, unit set) pairs plus a generic configuration MILP."""

    def __init__(self, instance=INSTANCE, processed="data/processed", gen_jobs=None, gen_crews=1,
                 full_hour_pricing=False, copper=True, progress=True, price=True):
        started = time.perf_counter()
        validate_instance(instance, processed)
        self.instance = Path(instance)
        self.d = UnitOutageDispatch(processed)
        tx = read_csv(self.instance / "jobs.csv")
        for j in tx:
            for k in ("duration_weeks", "crew_area", "crew_demand", "release_week", "deadline_week"):
                j[k] = int(j[k])
            j.update(area=j["crew_area"], crew_area=f"T{j['crew_area']}", kind="transmission")
        self.jobs = tx + list(gen_jobs or [])
        self.tx = [i for i, j in enumerate(self.jobs) if j["kind"] == "transmission"]
        self.gen = [i for i, j in enumerate(self.jobs) if j["kind"] == "generator"]
        self.crews = {(f"T{r['area']}", int(r["week"])): int(r["available_crews"])
                      for r in read_csv(self.instance / "crews.csv")}
        for t in range(1, 53):
            for a in (1, 2, 3):
                self.crews[(f"G{a}", t)] = gen_crews
        self.conflicts = read_csv(self.instance / "conflicts.csv")
        self.lookup = {j["job_id"]: i for i, j in enumerate(self.jobs)}
        self.weeks = sorted({t for j in self.jobs for t in range(j["release_week"], j["deadline_week"] + 1)})
        self.full_hour_pricing = full_hour_pricing
        if full_hour_pricing:
            reps = [{"hour_index": h, "week": h // 168 + 1, "weight_hours": 1} for h in range(len(self.d.demand))]
        else:
            reps = self.d.reps
        self.hours = defaultdict(list)
        for r in reps:
            if int(r["week"]) in self.weeks:
                self.hours[int(r["week"])].append((int(r["hour_index"]), int(r["weight_hours"])))
        self.cache = {}
        self.base = ({t: sum(w * self.price(h, ())["objective_usd_per_hour"] for h, w in self.hours[t]) for t in self.weeks}
                     if price else {})
        self.table, self.copper, self.counts, self.sets = {}, {}, [], {}
        self.infeasible = []
        for t in self.weeks:
            eligible = [i for i in range(len(self.jobs)) if self.eligible(i, t)]
            by_pool = defaultdict(list)
            for i in eligible:
                by_pool[self.jobs[i]["crew_area"]].append(i)
            # Crew pruning first: enumerate subsets per crew pool, then combine pools.
            options = []
            for pool, members in sorted(by_pool.items()):
                subsets = []
                for r in range(len(members) + 1):
                    for combo in itertools.combinations(members, r):
                        if sum(self.jobs[i]["crew_demand"] for i in combo) <= self.crews[(pool, t)]:
                            subsets.append(combo)
                options.append(subsets)
            crew_ok = [frozenset(itertools.chain(*parts)) for parts in itertools.product(*options)]
            ids = lambda s: {self.jobs[i]["job_id"] for i in s}
            sets = [s for s in crew_ok if not any(p["job_1"] in ids(s) and p["job_2"] in ids(s) for p in self.conflicts)]
            priced = 0
            self.sets[t] = sets
            for s in (sets if price else ()):
                tokens = tuple(sorted(self.jobs[i]["branch_id"] for i in s))
                try:
                    cost = sum(w * self.price(h, tokens)["objective_usd_per_hour"] for h, w in self.hours[t])
                except RuntimeError as exc:
                    if "infeasible" not in str(exc).lower():
                        raise
                    self.infeasible.append({"week": t, "outages": " ".join(tokens)})
                    continue
                self.table[(t, s)] = cost - self.base[t]
                priced += 1
            if copper:
                units = [i for i in eligible if self.jobs[i]["kind"] == "generator"]
                for s in {s & frozenset(units) for s in sets}:
                    gi = [self.d.gen_index[self.jobs[i]["generator_id"]] for i in s]
                    self.copper[(t, s)] = sum(w * (self.d.copper_plate(h, gi) - self.d.copper_plate(h)) for h, w in self.hours[t])
            n_tx = sum(self.jobs[i]["kind"] == "transmission" for i in eligible)
            self.counts.append({"week": t, "eligible_transmission": n_tx, "eligible_generator": len(eligible) - n_tx,
                                "all_subsets": 2 ** len(eligible), "after_crews": len(crew_ok),
                                "after_conflicts": len(sets), "electrically_feasible": priced})
            if progress:
                print(f"week {t}: {len(eligible)} eligible, {2 ** len(eligible)} subsets, {len(crew_ok)} after crews, "
                      f"{priced} priced; {self.d.lp_solves} LPs, {time.perf_counter() - started:.0f}s", flush=True)
        self.pricing_seconds = time.perf_counter() - started

    def eligible(self, i, t):
        j = self.jobs[i]
        return j["release_week"] <= t <= j["deadline_week"]

    def price(self, hour, tokens):
        key = (hour, tuple(sorted(tokens)))
        if key not in self.cache:
            self.cache[key] = self.d.solve(hour, tokens)
        return self.cache[key]

    def start_range(self, i):
        j = self.jobs[i]
        return range(j["release_week"], j["deadline_week"] - j["duration_weeks"] + 2)

    def solve(self, members, table, fixed=None, time_limit=120, gap=1e-6):
        """Configuration MILP over jobs `members`, weekly set costs `table[(t, S)]`, S subset of members.

        (S1) one start per job, (S2) activity, (C1) one set per week, (C2) set matches activity.
        Crews and conflicts hold because `table` holds only crew- and conflict-feasible sets.
        `fixed` maps job_id -> start for jobs whose start is given (sequential stages).
        """
        members = sorted(members)
        fixed = fixed or {}
        starts = [(i, s) for i in members for s in self.start_range(i)]
        weeks = sorted({t for (t, _) in table})
        ypos = {(i, t): len(starts) + k for k, (i, t) in enumerate(itertools.product(members, weeks))}
        configs = sorted(table.items(), key=lambda kv: (kv[0][0], sorted(kv[0][1])))
        nz = len(configs)
        n = len(starts) + len(ypos) + nz
        c = np.zeros(n)
        lo, hi = np.zeros(n), np.ones(n)
        integrality = np.zeros(n, dtype=np.int32)
        integrality[:len(starts)] = 1
        for k, (i, s) in enumerate(starts):
            if self.jobs[i]["job_id"] in fixed:
                lo[k] = hi[k] = float(fixed[self.jobs[i]["job_id"]] == s)
        rows, cols, vals, rlo, rhi = [], [], [], [], []

        def add(entries, a, b):
            r = len(rlo)
            for col, v in entries:
                rows.append(r)
                cols.append(col)
                vals.append(v)
            rlo.append(a)
            rhi.append(b)

        for i in members:
            add([(k, 1) for k, (j, _) in enumerate(starts) if j == i], 1, 1)
            for t in weeks:
                act = [(k, -1) for k, (j, s) in enumerate(starts) if j == i and s <= t < s + self.jobs[i]["duration_weeks"]]
                add([(ypos[(i, t)], 1)] + act, 0, 0)
        by_week = defaultdict(list)
        for k, ((t, s), cost) in enumerate(configs):
            col = len(starts) + len(ypos) + k
            c[col] = cost / 1000.0
            by_week[t].append((col, s))
        for t in weeks:
            add([(col, 1) for col, _ in by_week[t]], 1, 1)
            for i in members:
                add([(ypos[(i, t)], 1)] + [(col, -1) for col, s in by_week[t] if i in s], 0, 0)
        A = coo_matrix((vals, (rows, cols)), shape=(len(rlo), n)).tocsc()
        t0 = time.perf_counter()
        res = milp(c, integrality=integrality, bounds=Bounds(lo, hi), constraints=LinearConstraint(A, rlo, rhi),
                   options={"time_limit": float(time_limit), "mip_rel_gap": gap})
        report = {"status": int(res.status), "message": res.message, "solve_seconds": time.perf_counter() - t0,
                  "objective_usd": None if res.fun is None else float(res.fun * 1000),
                  "reported_mip_gap": None if getattr(res, "mip_gap", None) is None else float(res.mip_gap),
                  "mip_nodes": int(getattr(res, "mip_node_count", 0) or 0),
                  "start_binaries": len(starts), "configuration_columns": nz, "rows": len(rlo)}
        if res.x is None:
            return report, None
        out = {self.jobs[i]["job_id"]: s for k, (i, s) in enumerate(starts) if res.x[k] > 0.5}
        return report, out

    # Restricted cost tables for each planning stage -------------------------------------------
    def joint_table(self):
        return dict(self.table)

    def restricted(self, members, source):
        keep = frozenset(members)
        return {(t, s): v for (t, s), v in source.items() if s <= keep}

    def check(self, starts):
        """Windows, crew pools and conflicts for a complete calendar."""
        if set(starts) != {j["job_id"] for j in self.jobs}:
            raise ValueError("Calendar must give every job one start")
        active = defaultdict(set)
        for i, j in enumerate(self.jobs):
            s = starts[j["job_id"]]
            if s not in self.start_range(i):
                raise ValueError(f"{j['job_id']} starts outside its window")
            for t in range(s, s + j["duration_weeks"]):
                active[t].add(i)
        for t, members in active.items():
            use = Counter()
            for i in members:
                use[self.jobs[i]["crew_area"]] += self.jobs[i]["crew_demand"]
            for pool, v in use.items():
                if v > self.crews[(pool, t)]:
                    raise ValueError(f"Crew pool {pool} exceeded in week {t}")
            ids = {self.jobs[i]["job_id"] for i in members}
            if any(p["job_1"] in ids and p["job_2"] in ids for p in self.conflicts):
                raise ValueError(f"Conflict pair overlaps in week {t}")
        return active

    def replay(self, starts, full_hours=True, fresh=True):
        """Price a complete calendar with fixed-outage LPs on representative or all 8,736 hours.

        fresh=True builds a new dispatch object, so no cached LP from the pricing stage is reused.
        Weeks with nothing out contribute exactly zero and are skipped.
        """
        active = self.check(starts)
        d = UnitOutageDispatch(self.d.root) if fresh else self.d
        if full_hours:
            obs = defaultdict(list)
            for h in range(len(d.demand)):
                obs[h // 168 + 1].append((h, 1))
        else:
            obs = defaultdict(list)
            for r in d.reps:
                obs[int(r["week"])].append((int(r["hour_index"]), int(r["weight_hours"])))
        weekly, total, worst = {}, 0.0, 0.0
        for t in sorted(active):
            tokens = tuple(sorted(self.jobs[i]["branch_id"] for i in active[t]))
            if not tokens:
                continue
            inc = 0.0
            for h, w in obs[t]:
                base = self.base_cache(d, h)
                out = d.solve(h, tokens)
                worst = max(worst, out["max_ac_flow_limit_violation_mw"], out["max_dc_flow_limit_violation_mw"],
                            out["max_outaged_branch_flow_mw"], out["max_outaged_unit_mw"])
                inc += w * (out["objective_usd_per_hour"] - base)
            weekly[t] = inc
            total += inc
        return {"incremental_cost_usd": total, "weekly_incremental_usd": weekly,
                "hours": "all_8736" if full_hours else "156_representative",
                "max_flow_or_unit_violation_mw": worst, "network_feasible": True}

    def base_cache(self, d, h):
        key = (id(d), h)
        if not hasattr(self, "_base"):
            self._base = {}
        if key not in self._base:
            self._base[key] = d.solve(h, ())["objective_usd_per_hour"]
        return self._base[key]

    def table_cost(self, starts, table):
        """Objective value of a complete calendar under a weekly set-cost table."""
        active = self.check(starts)
        total = 0.0
        for t in self.weeks:
            total += table[(t, frozenset(active.get(t, set())))]
        return total

    def calendar_rows(self, starts):
        return [{"job_id": j["job_id"], "kind": j["kind"], "resource": j["branch_id"], "crew_pool": j["crew_area"],
                 "release_week": j["release_week"], "deadline_week": j["deadline_week"],
                 "duration_weeks": j["duration_weeks"], "start_week": starts[j["job_id"]],
                 "finish_week": starts[j["job_id"]] + j["duration_weeks"] - 1} for j in self.jobs]


def plans(model, time_limit=120):
    """Joint optimum and the three sequential plans. Returns {name: (starts, stage_reports)}."""
    tx_ids = {model.jobs[i]["job_id"] for i in model.tx}
    gen_ids = {model.jobs[i]["job_id"] for i in model.gen}
    everything = range(len(model.jobs))
    joint = model.joint_table()
    out = {}
    rep, starts = model.solve(everything, joint, time_limit=time_limit)
    out["joint"] = (starts, {"joint": rep})

    def second_stage(first_starts, keep_ids):
        fixed = {k: v for k, v in first_starts.items() if k in keep_ids}
        return model.solve(everything, joint, fixed=fixed, time_limit=time_limit)

    stage_tables = {"gen_first_intact": model.restricted(model.gen, joint),
                    "tx_first": model.restricted(model.tx, joint)}
    if model.copper:
        stage_tables["gen_first_copper"] = model.copper
    for name in ("gen_first_copper", "gen_first_intact", "tx_first"):
        if name not in stage_tables:
            continue
        members = model.tx if name == "tx_first" else model.gen
        r1, s1 = model.solve(members, stage_tables[name], time_limit=time_limit)
        if s1 is None:
            out[name] = (None, {"stage1": r1})
            continue
        r2, s2 = second_stage(s1, tx_ids if name == "tx_first" else gen_ids)
        out[name] = (s2, {"stage1": r1, "stage2": r2, "stage1_starts": s1})
    return out


class LazyFullHour:
    """Exact full-hour configuration costs, priced only where the MILP needs them.

    Every configuration (t, B u U) has a valid lower bound on its full-hour cost:
      per hour h, Q_h(B, U) >= Q_h(B, U') for U' subset of U (fewer units, smaller feasible set)
                  Q_h(B, U) >= CP_h(U)        (copper plate relaxes the network)
    and Q_h(B, U) = Q_h(B, U') exactly when every unit in U minus U' produces 0 MW in the
    optimal dispatch of (B, U'), because that dispatch stays feasible and optimal.
    The MILP runs on exact costs where priced and on bounds elsewhere; we price the sets of
    its calendar exactly and repeat. A calendar that uses only exactly priced sets is optimal.
    """

    def __init__(self, model, progress=True):
        self.m, self.d = model, model.d
        self.d.track = [self.d.gen_index[model.jobs[i]["generator_id"]] for i in model.gen]
        self.col = {i: k for k, i in enumerate(model.gen)}
        self.genset = frozenset(model.gen)
        self.hours = {t: [h for h, _ in model.hours[t]] for t in model.weeks}
        self.vec, self.cp, self.lb, self.bad = {}, {}, {}, set()
        self.exact_lps = self.reused_hours = 0
        self.progress = progress
        started = time.perf_counter()
        self.base = {}
        for t in model.weeks:
            self.base[t] = self.price(t, frozenset())[0].sum()
        # Stage A: every transmission-only set, which anchors all lower bounds.
        for t in model.weeks:
            for S in model.sets[t]:
                if not S & self.genset:
                    self.price(t, S)
            if progress:
                print(f"full-hour stage A week {t}: {self.exact_lps} LPs, {time.perf_counter() - started:.0f}s", flush=True)
        self.stage_a_seconds = time.perf_counter() - started

    def price(self, t, S):
        if (t, S) in self.vec:
            return self.vec[(t, S)]
        B, U = S - self.genset, S & self.genset
        subsets = [(B | frozenset(c)) for r in range(len(U)) for c in itertools.combinations(sorted(U), r)]
        known = [(sub, self.vec[(t, sub)]) for sub in subsets if (t, sub) in self.vec]
        cost = np.zeros(len(self.hours[t]))
        tracked = np.zeros((len(self.hours[t]), len(self.col)))
        tokens = tuple(sorted(self.m.jobs[i]["branch_id"] for i in S))
        try:
            for k, h in enumerate(self.hours[t]):
                hit = None
                for sub, (c, tr) in known:
                    extra = [self.col[i] for i in U - sub]
                    if np.all(tr[k, extra] <= 1e-7):
                        hit = (c[k], tr[k])
                        break
                if hit is None:
                    out = self.d.solve(h, tokens)
                    self.exact_lps += 1
                    hit = (out["objective_usd_per_hour"], out["tracked_mw"])
                else:
                    self.reused_hours += 1
                cost[k], tracked[k] = hit
        except RuntimeError as exc:
            if "infeasible" not in str(exc).lower():
                raise
            self.bad.add((t, S))
            return None
        self.vec[(t, S)] = (cost, tracked)
        for key in [key for key in self.lb if key[0] == t and key[1] - self.genset == B]:
            del self.lb[key]
        return self.vec[(t, S)]

    def copper(self, t, U):
        if (t, U) not in self.cp:
            gi = [self.d.track[self.col[i]] for i in U]
            self.cp[(t, U)] = np.array([self.d.copper_plate(h, gi) for h in self.hours[t]])
        return self.cp[(t, U)]

    def cost(self, t, S):
        """Exact incremental cost if priced, else the lower bound. None if known infeasible."""
        if (t, S) in self.bad or (t, S - self.genset) in self.bad:
            return None
        if (t, S) in self.vec:
            return self.vec[(t, S)][0].sum() - self.base[t]
        if (t, S) not in self.lb:
            B, U = S - self.genset, S & self.genset
            bound = self.copper(t, U).copy()
            for r in range(len(U)):
                for c in itertools.combinations(sorted(U), r):
                    sub = B | frozenset(c)
                    if (t, sub) in self.vec:
                        bound = np.maximum(bound, self.vec[(t, sub)][0])
            self.lb[(t, S)] = bound.sum() - self.base[t]
        return self.lb[(t, S)]

    def table(self, members):
        keep = frozenset(members)
        out = {}
        for t in self.m.weeks:
            for S in self.m.sets[t]:
                if S <= keep:
                    c = self.cost(t, S)
                    if c is not None:
                        out[(t, S)] = c
        return out

    def solve(self, members, fixed=None, time_limit=120, max_iterations=400):
        members = sorted(members)
        started, history, best = time.perf_counter(), [], None
        for it in range(1, max_iterations + 1):
            report, starts = self.m.solve(members, self.table(members), fixed=fixed, time_limit=time_limit)
            if starts is None:
                return report, None, {"iterations": it, "history": history}
            active = defaultdict(set)
            for i in members:
                s = starts[self.m.jobs[i]["job_id"]]
                for t in range(s, s + self.m.jobs[i]["duration_weeks"]):
                    active[t].add(i)
            chosen = [(t, frozenset(active.get(t, set()))) for t in self.m.weeks]
            new = [(t, S) for t, S in chosen if (t, S) not in self.vec]
            for t, S in new:
                self.price(t, S)
            if all((t, S) in self.vec for t, S in chosen):
                true = sum(self.vec[(t, S)][0].sum() - self.base[t] for t, S in chosen)
                if best is None or true < best[0]:
                    best = (true, starts)
            history.append({"iteration": it, "bound_usd": report["objective_usd"],
                            "new_sets_priced": len(new), "best_exact_usd": None if best is None else best[0]})
            if self.progress and (it % 10 == 0 or not new):
                print(f"  lazy it {it}: bound {report['objective_usd']:.0f}, best {best[0] if best else None}, "
                      f"{len(self.vec)} sets priced, {self.exact_lps} LPs, {time.perf_counter() - started:.0f}s", flush=True)
            if not new:
                report["objective_usd"] = best[0]
                return report, starts, {"iterations": it, "lazy_seconds": time.perf_counter() - started,
                                        "proven_optimal": True, "final_bound_usd": history[-1]["bound_usd"]}
        return report, best[1] if best else None, {"iterations": max_iterations, "proven_optimal": False,
                                                    "best_exact_usd": best[0] if best else None,
                                                    "final_bound_usd": history[-1]["bound_usd"]}


def _record(model, name, starts, reports, objective, check, out, tag):
    rec = {"stages": reports, "starts": starts, "priced_objective_usd": objective}
    write_csv(out / f"{tag}_{name}_calendar.csv", model.calendar_rows(starts))
    print(f"{tag} {name}: replaying", flush=True)
    t0 = time.perf_counter()
    rec["representative_replay"] = model.replay(starts, full_hours=False)
    rec["full_year_replay"] = model.replay(starts, full_hours=True)
    rec["replay_seconds"] = time.perf_counter() - t0
    replayed = rec[check]["incremental_cost_usd"]
    if abs(replayed - objective) > 0.05:
        raise RuntimeError(f"{tag} {name}: priced objective {objective} disagrees with fresh replay {replayed}")
    print(json.dumps({name: {"rep": round(rec["representative_replay"]["incremental_cost_usd"]),
                             "year": round(rec["full_year_replay"]["incremental_cost_usd"])}}), flush=True)
    return rec


def _coordination(results):
    j = results["joint"]
    return {name: {"representative": r["representative_replay"]["incremental_cost_usd"] - j["representative_replay"]["incremental_cost_usd"],
                   "full_year": r["full_year_replay"]["incremental_cost_usd"] - j["full_year_replay"]["incremental_cost_usd"]}
            for name, r in results.items() if name != "joint"}


def interaction_stats(model, calendars):
    """Branch-unit interaction I_t(B, U) = Q_t(B u U) - Q_t(B) - Q_t(U) + Q_t(empty), rep hours."""
    gen = frozenset(model.gen)
    vals = []
    for (t, S), v in model.table.items():
        B, U = S - gen, S & gen
        if B and U:
            vals.append(v - model.table[(t, B)] - model.table[(t, U)])
    vals = np.array(vals)
    split = {}
    for name, starts in calendars.items():
        active = model.check(starts)
        parts = {"transmission_only_usd": 0.0, "generator_only_usd": 0.0, "interaction_usd": 0.0}
        for t in model.weeks:
            S = frozenset(active.get(t, set()))
            B, U = S - gen, S & gen
            parts["transmission_only_usd"] += model.table[(t, B)]
            parts["generator_only_usd"] += model.table[(t, U)]
            parts["interaction_usd"] += model.table[(t, S)] - model.table[(t, B)] - model.table[(t, U)]
        split[name] = parts
    return {"mixed_configurations": int(len(vals)), "max_abs_interaction_usd": float(np.abs(vals).max()),
            "min_interaction_usd": float(vals.min()), "max_interaction_usd": float(vals.max()),
            "mixed_with_abs_interaction_above_100_usd": int((np.abs(vals) > 100).sum()),
            "calendar_decomposition": split, "hours": "156_representative"}


def _jobs(placement, processed, instance):
    return generator_jobs(processed) if placement == "random" else colocated_jobs(processed, instance)


def run(placement="random", instance=INSTANCE, processed="data/processed", output=OUTPUT, time_limit=120):
    """Representative-hour pricing, all four plans, full-year replay."""
    out = Path(output)
    tag = f"{placement}_representative"
    t_all = time.perf_counter()
    gjobs = _jobs(placement, processed, instance)
    write_csv(out / f"generator_jobs_{placement}.csv", gjobs)
    model = JointModel(instance, processed, gjobs)
    write_csv(out / f"configuration_counts_{tag}.csv", model.counts)
    summary = {"instance": Path(instance).name, "seed": SEED, "placement": placement, "pricing_hours": "156_representative",
               "generator_crews_per_area": 1, "transmission_crews": "instance crews.csv (2 per area)",
               "generator_jobs": gjobs,
               "configurations": {"all_subsets": sum(c["all_subsets"] for c in model.counts),
                                  "after_crews": sum(c["after_crews"] for c in model.counts),
                                  "after_conflicts": sum(c["after_conflicts"] for c in model.counts),
                                  "electrically_feasible": len(model.table),
                                  "electrically_infeasible": len(model.infeasible),
                                  "transmission_only_feasible": sum(1 for (t, s) in model.table if not s & frozenset(model.gen)),
                                  "pricing_lps": model.d.lp_solves, "pricing_seconds": model.pricing_seconds},
               "infeasible_configurations": model.infeasible[:50]}
    print(json.dumps(summary["configurations"]), flush=True)
    t_opt = time.perf_counter()
    plan_set = plans(model, time_limit)
    summary["optimization_seconds"] = time.perf_counter() - t_opt
    results = {}
    for name, (starts, reports) in plan_set.items():
        if starts is None:
            results[name] = {"stages": reports, "feasible": False}
            continue
        results[name] = _record(model, name, starts, reports, model.table_cost(starts, model.table),
                                "representative_replay", out, tag)
    summary["plans"] = results
    summary["value_of_coordination_usd"] = _coordination(results)
    summary["interaction"] = interaction_stats(model, {n: r["starts"] for n, r in results.items() if "starts" in r})
    r, s = model.solve(model.tx, model.restricted(model.tx, model.table), time_limit=time_limit)
    summary["transmission_only_check"] = {"objective_usd": r["objective_usd"], "starts": s,
                                          "note": "must equal the core configuration MILP (-147,705.58 USD, rep hours)"}
    summary["total_seconds"] = time.perf_counter() - t_all
    summary["scipy_version"] = scipy.__version__
    summary["units"] = "USD above the intact network with every unit available; weeks of 2020, source-local time"
    write_json(out / f"summary_{tag}.json", summary)
    return summary


def run_full_hour(placement="random", instance=INSTANCE, processed="data/processed", output=OUTPUT, time_limit=120):
    """Full-hour pricing (all 8,736 h) of all four plans by lazy exact pricing."""
    out = Path(output)
    tag = f"{placement}_full_hour"
    t_all = time.perf_counter()
    gjobs = _jobs(placement, processed, instance)
    model = JointModel(instance, processed, gjobs, full_hour_pricing=True, copper=False, price=False)
    lazy = LazyFullHour(model)
    everything = range(len(model.jobs))
    tx_ids = {model.jobs[i]["job_id"] for i in model.tx}
    gen_ids = {model.jobs[i]["job_id"] for i in model.gen}
    plan_set = {}
    r, s, info = lazy.solve(everything, time_limit=time_limit)
    plan_set["joint"] = (s, {"joint": r, "lazy": info})
    print("joint full-hour done", json.dumps(info.get("proven_optimal")), flush=True)
    # Generators first, copper plate on all hours.
    cp_table = {}
    for t in model.weeks:
        for U in {S & lazy.genset for S in model.sets[t]}:
            cp_table[(t, U)] = (lazy.copper(t, U) - lazy.copper(t, frozenset())).sum()
    r1, s1 = model.solve(model.gen, cp_table, time_limit=time_limit)
    r2, s2, info = lazy.solve(everything, fixed={k: v for k, v in s1.items() if k in gen_ids}, time_limit=time_limit)
    plan_set["gen_first_copper"] = (s2, {"stage1": r1, "stage1_starts": s1, "stage2": r2, "lazy": info})
    r1, s1, i1 = lazy.solve(model.gen, time_limit=time_limit)
    r2, s2, info = lazy.solve(everything, fixed={k: v for k, v in s1.items() if k in gen_ids}, time_limit=time_limit)
    plan_set["gen_first_intact"] = (s2, {"stage1": r1, "stage1_starts": s1, "stage1_lazy": i1, "stage2": r2, "lazy": info})
    r1, s1, i1 = lazy.solve(model.tx, time_limit=time_limit)
    r2, s2, info = lazy.solve(everything, fixed={k: v for k, v in s1.items() if k in tx_ids}, time_limit=time_limit)
    plan_set["tx_first"] = (s2, {"stage1": r1, "stage1_starts": s1, "stage1_lazy": i1, "stage2": r2, "lazy": info})
    results = {}
    for name, (starts, reports) in plan_set.items():
        objective = reports.get("joint", reports.get("stage2"))["objective_usd"]
        results[name] = _record(model, name, starts, reports, objective, "full_year_replay", out, tag)
    total = sum(len(model.sets[t]) for t in model.weeks)
    summary = {"instance": Path(instance).name, "seed": SEED, "placement": placement, "pricing_hours": "all_8736",
               "generator_jobs": gjobs, "plans": results, "value_of_coordination_usd": _coordination(results),
               "transmission_only_full_hour_objective_usd": plan_set["tx_first"][1]["stage1"]["objective_usd"],
               "lazy_pricing": {"crew_feasible_sets": total, "sets_priced_exactly": len(lazy.vec),
                                "sets_found_infeasible": len(lazy.bad), "dispatch_lps": lazy.exact_lps,
                                "hours_reused_from_idle_units": lazy.reused_hours,
                                "exhaustive_lps_would_be": total * 168, "stage_a_seconds": lazy.stage_a_seconds},
               "total_seconds": time.perf_counter() - t_all, "scipy_version": scipy.__version__,
               "units": "USD above the intact network with every unit available; weeks of 2020, source-local time"}
    write_json(out / f"summary_{tag}.json", summary)
    return summary


def collect(output=OUTPUT):
    """Merge the per-run summaries into summary.json (every number in the report table)."""
    out = Path(output)
    merged = {}
    for f in sorted(out.glob("summary_*_*.json")):
        merged[f.stem[len("summary_"):]] = json.loads(f.read_text())
    table = {}
    for key, s in merged.items():
        table[key] = {name: {"representative_usd": r["representative_replay"]["incremental_cost_usd"],
                             "full_year_usd": r["full_year_replay"]["incremental_cost_usd"]}
                      for name, r in s["plans"].items()}
    write_json(out / "summary.json", {"table": table, "value_of_coordination_usd":
                                      {k: s["value_of_coordination_usd"] for k, s in merged.items()},
                                      "runs": merged})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--placement", nargs="+", default=["random", "colocated"], choices=["random", "colocated"])
    p.add_argument("--full-hour-pricing", action="store_true", help="also run full-hour lazy pricing")
    p.add_argument("--skip-representative", action="store_true")
    p.add_argument("--time-limit", type=float, default=120)
    p.add_argument("--output", default=OUTPUT)
    a = p.parse_args()
    for placement in a.placement:
        if not a.skip_representative:
            run(placement, output=a.output, time_limit=a.time_limit)
        if a.full_hour_pricing:
            run_full_hour(placement, output=a.output, time_limit=a.time_limit)
    collect(a.output)
