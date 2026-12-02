"""Hour generation: exact full-year configuration pricing on demand.

The full-hour configuration MILP prices every feasible weekly outage set S on
all 168 hours of its week, which costs one DC dispatch LP per (hour, set). This
module reaches the same optimum, with a certificate, while solving a fraction
of those LPs. It combines two ideas.

1. Exact screening without an LP. If the intact network is uncongested in hour
   h (its dispatch cost equals the copper-plate merit-order cost), then
   copper-plate cost <= c_h(S) for every S, so the increment is never negative.
   If moreover the intact optimal injections remain within every rating after
   the outage of S (a DC power flow on the outaged topology), that dispatch is
   feasible for S and c_h(S) = c_h(empty): the increment is exactly zero.
   Otherwise the hour keeps a valid lower bound: 0 in uncongested hours,
   copper-plate minus intact cost in congested ones.

2. Dual bounds across hours. A dual of the LP for set S at one hour gives,
   by weak Lagrangian duality, a valid lower bound on c_h(S) at every hour,
   since only demand and availability change with h.

3. Lazy exact pricing (hour generation). Each set is priced at the sum over its
   week of exact hourly increments where known and valid lower bounds
   elsewhere. The MILP on these prices gives a lower bound on the full-hour
   optimum. We replay the chosen calendar exactly, which solves the LPs of its
   unknown (hour, set) pairs only and gives an exact incumbent. The pairs become
   exact and we repeat until incumbent minus bound falls below a tolerance. If
   the chosen calendar is already fully exact its price equals its cost and
   the bound closes, so the loop terminates finitely at a certified optimum.

A heuristic variant (sampled hours with a control-variate correction, the
starting idea of this extension) is kept for comparison: it prices every set on
its week's sampled hours plus the baseline difference and grows the sample at
the hours where the replayed calendar deviates most from its price.

Run ``python -m rts_maintenance.ext_hour_generation`` to reproduce
``results/extensions/hour_generation/`` (about 25 minutes on one core), or
``python -m rts_maintenance.ext_hour_generation batched s42_j10_k2_wide`` for one case.
"""
import itertools
import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.optimize import linprog

from .io import read_csv, write_json
from .scheduling import ScheduleModel, angle_bounds

HOURS_PER_WEEK = 168
OUT = Path("results/extensions/hour_generation")


class HourGenerationModel(ScheduleModel):
    """Configuration MILP whose weekly set prices come from an exact/bound table."""

    def build_separable(self, screening):
        pass

    def __init__(self, instance, processed="data/processed", screening=None, eps_usd_per_hour=1e-3,
                 flow_tolerance_mw=1e-6):
        started = time.perf_counter()
        super().__init__(instance, processed, screening, network=False)
        self.network = True
        self.eps = eps_usd_per_hour
        self.flow_tol = flow_tolerance_mw
        self.lp_cache = {}          # (hour, outage tuple) -> objective USD/h or None if infeasible
        self.intact_x = {}          # hour -> intact LP solution
        self.pool = {}              # outage tuple -> stored dual Lagrangians
        self.dual_checks = []       # LP optimum minus own-hour Lagrangian (should be ~0)
        d = self.d
        self.angle_box = angle_bounds(d.branches, self.branch_job, d.nn)
        self.ratings = np.array([float(b["rating_mw"]) for b in d.branches])
        self.bvals = np.array([float(b["b_mw_per_rad"]) for b in d.branches])
        self.fr = np.array([int(b["from_index"]) for b in d.branches])
        self.to = np.array([int(b["to_index"]) for b in d.branches])
        self.bidx = {b["branch_id"]: i for i, b in enumerate(d.branches)}
        self.gen_bus = np.array([int(g["bus_index"]) for g in d.generators])
        self.dc_fr = np.array([int(b["from_index"]) for b in d.dc], dtype=int)
        self.dc_to = np.array([int(b["to_index"]) for b in d.dc], dtype=int)
        # Enumerate crew- and conflict-feasible sets per week (no pricing yet).
        self.configurations = []
        for week in self.weeks:
            eligible = [i for i in range(len(self.jobs)) if self.active_starts[(i, week)]]
            for bits in itertools.product((0, 1), repeat=len(eligible)):
                selected = [i for i, bit in zip(eligible, bits) if bit]
                ids = {self.jobs[i]["job_id"] for i in selected}
                use = Counter()
                for i in selected:
                    use[self.jobs[i]["crew_area"]] += self.jobs[i]["crew_demand"]
                if any(v > self.crews[(a, week)] for a, v in use.items()):
                    continue
                if any(p["job_1"] in ids and p["job_2"] in ids for p in self.conflicts):
                    continue
                self.configurations.append({"week": week, "jobs": selected,
                                            "branches": tuple(sorted(self.jobs[i]["branch_id"] for i in selected))})
        old = self.nvars
        self.zoff = old
        extra = len(self.configurations)
        self.nvars += extra
        self.objective = np.zeros(self.nvars)
        self.lower = np.r_[self.lower, np.zeros(extra)]
        self.upper = np.r_[self.upper, np.ones(extra)]
        self.integrality = np.r_[self.integrality, np.zeros(extra, dtype=np.int32)]
        for week in self.weeks:
            idx = [(old + k, c) for k, c in enumerate(self.configurations) if c["week"] == week]
            self.rows.add([(k, 1) for k, _ in idx], 1, 1)
            for i in range(len(self.jobs)):
                self.rows.add([(self.y(i, week), 1)] + [(k, -1) for k, c in idx if i in c["jobs"]], 0, 0)
        self.constraint = self.rows.constraint(self.nvars)
        self.enumeration_seconds = time.perf_counter() - started

    # ----- hourly LP oracle with its own counter -------------------------------------------
    def lp(self, hour, outages=()):
        key = (int(hour), tuple(sorted(outages)))
        if key not in self.lp_cache:
            d = self.d
            matrix = d.matrix(frozenset(outages))
            rhs = np.r_[d.demand[hour], np.zeros(matrix.shape[0] - d.nn)]
            res = linprog(d.objective, A_eq=matrix, b_eq=rhs, bounds=d.bounds(hour, frozenset(outages), False),
                          method="highs")
            if res.status == 2:
                self.lp_cache[key] = None
            elif not res.success:
                raise RuntimeError(f"LP failed at hour {hour}: {res.message}")
            else:
                self.lp_cache[key] = float(res.fun)
                if not outages:
                    self.intact_x[int(hour)] = res.x
                self.add_dual(key[1], matrix, res, hour)
        return self.lp_cache[key]

    def add_dual(self, outages, matrix, res, hour):
        """Store the Lagrangian of an LP dual so it bounds the same topology at every hour.

        For equality multipliers y, L_h(y) = b_h.y + sum_i min(r_i l_i, r_i u_i) with
        r = c - A^T y is a lower bound on c_h(S) for ANY y (weak Lagrangian duality,
        box kept). A depends on S only; b_h (demand) and the generator caps depend
        on h. Angles are free in the LP; we use the valid bounds (N7), which every
        feasible point satisfies, so the box term stays finite.
        """
        d = self.d
        y = res.eqlin.marginals
        r = d.objective - matrix.T @ y
        lo = np.zeros(d.nvars)
        hi = np.zeros(d.nvars)
        out = set(outages)
        for i, b in enumerate(d.branches):
            if b["branch_id"] not in out:
                lo[d.flow_offset + i], hi[d.flow_offset + i] = -self.ratings[i], self.ratings[i]
        for i, b in enumerate(d.dc):
            cap = float(b["capacity_mw"])
            lo[d.dc_offset + i], hi[d.dc_offset + i] = -cap, cap
        lo[d.angle_offset:d.shed_offset] = -self.angle_box
        hi[d.angle_offset:d.shed_offset] = self.angle_box
        rest = slice(d.ng, d.nvars)
        const = float(np.minimum(r[rest] * lo[rest], r[rest] * hi[rest]).sum())
        lam, rgen = np.asarray(y[:d.nn], float), np.asarray(r[:d.ng], float)
        pool = self.pool.setdefault(outages, {"lam": [], "rgen": [], "const": [], "keys": set()})
        sig = (tuple(np.round(lam, 3)), tuple(np.round(rgen, 3)))
        if sig in pool["keys"]:
            return
        pool["keys"].add(sig)
        pool["lam"].append(lam)
        pool["rgen"].append(rgen)
        pool["const"].append(const)
        check = self.lagrangian(outages, np.array([hour]), last_only=True)[0]
        if check > res.fun + 1e-3 * max(1.0, abs(res.fun)):
            raise RuntimeError(f"Lagrangian bound {check} exceeds LP optimum {res.fun} at hour {hour}")
        self.dual_checks.append(float(res.fun - check))

    def lagrangian(self, outages, hours, last_only=False):
        """Best stored Lagrangian lower bound on c_h(S) for each hour in `hours` (-inf if none)."""
        pool = self.pool.get(tuple(outages))
        if not pool or not pool["lam"]:
            return np.full(len(hours), -np.inf)
        sl = slice(-1, None) if last_only else slice(None)
        lam = np.array(pool["lam"][sl])
        rgen = np.array(pool["rgen"][sl])
        const = np.array(pool["const"][sl])
        dem, cap = self.d.demand[hours], self.d.capacity[hours]
        gen = np.minimum(0.0, cap[:, None, :] * rgen[None, :, :]).sum(-1)
        return (dem @ lam.T + gen + const[None, :]).max(axis=1)

    def week_hours(self, week):
        return np.arange((week - 1) * HOURS_PER_WEEK, week * HOURS_PER_WEEK)

    # ----- screening ---------------------------------------------------------------------------
    def screen(self):
        """Intact LP per active hour, copper-plate bound, exact zero-increment certificates."""
        t0 = time.perf_counter()
        d = self.d
        hours = np.concatenate([self.week_hours(t) for t in self.weeks])
        self.base = {}
        self.cp = {}
        order = np.argsort(d.costs, kind="stable")
        for h in hours:
            self.base[int(h)] = self.lp(int(h))
            cap, load = d.capacity[h][order], d.demand[h].sum()
            fill = np.minimum(cap, np.maximum(load - np.r_[0, np.cumsum(cap)[:-1]], 0))
            self.cp[int(h)] = float(d.costs[order] @ fill)
        self.uncongested = {h: self.base[h] - self.cp[h] <= self.eps for h in self.base}
        self.base_arr = np.full(len(d.demand), np.nan)
        for h, v in self.base.items():
            self.base_arr[h] = v
        self._bound_cache, self._bound_size = {}, {}
        # Intact injections per hour (generation + HVDC transfers - demand) at each bus.
        inj = {}
        for h in hours:
            x = self.intact_x[int(h)]
            p = np.bincount(self.gen_bus, weights=x[:d.ng], minlength=d.nn) - d.demand[h]
            dcf = x[d.dc_offset:d.angle_offset]
            p -= np.bincount(self.dc_fr, weights=dcf, minlength=d.nn)
            p += np.bincount(self.dc_to, weights=dcf, minlength=d.nn)
            inj[int(h)] = p
        # Per configuration: exact[k] holds known hourly increments (nan = unknown),
        # bound[k] holds a valid lower bound for every hour.
        self.exact, self.bound = [], []
        self.screen_zero = 0
        for c in self.configurations:
            wh = self.week_hours(c["week"])
            lb = np.array([-self.eps if self.uncongested[int(h)] else self.cp[int(h)] - self.base[int(h)] for h in wh])
            ex = np.full(len(wh), np.nan)
            if not c["branches"]:
                ex[:] = 0.0
            else:
                flows = self.flows(c["branches"], np.array([inj[int(h)] for h in wh]))
                if flows is not None:
                    ok = (np.abs(flows) <= self.ratings + self.flow_tol).all(axis=1)
                    for n, h in enumerate(wh):
                        if ok[n] and self.uncongested[int(h)]:
                            ex[n] = 0.0
                            self.screen_zero += 1
            self.exact.append(ex)
            self.bound.append(lb)
        self.screen_seconds = time.perf_counter() - t0
        self.baseline_lps = len(hours)

    def flows(self, outages, injections):
        """DC power flow on the topology without `outages`; None if it islands a bus."""
        d = self.d
        keep = np.ones(d.nl, dtype=bool)
        for b in outages:
            keep[self.bidx[b]] = False
        incidence = np.zeros((d.nl, d.nn))
        incidence[np.arange(d.nl), self.fr] = 1
        incidence[np.arange(d.nl), self.to] = -1
        a = incidence[keep]
        lap = a.T @ (self.bvals[keep][:, None] * a)
        red = lap[1:, 1:]
        if np.linalg.matrix_rank(red) < d.nn - 1:
            return None
        theta = np.zeros((injections.shape[0], d.nn))
        theta[:, 1:] = np.linalg.solve(red, injections[:, 1:].T).T
        f = (theta[:, self.fr] - theta[:, self.to]) * self.bvals
        f[:, ~keep] = 0.0
        return f

    # ----- pricing helpers ---------------------------------------------------------------------
    def make_exact(self, k):
        """Solve the LPs of every unknown hour of configuration k; False if infeasible."""
        c = self.configurations[k]
        ex = self.exact[k]
        for n, h in enumerate(self.week_hours(c["week"])):
            if np.isnan(ex[n]):
                v = self.lp(int(h), c["branches"])
                if v is None:
                    return False
                ex[n] = v - self.base[int(h)]
        return True

    def hour_bounds(self, k):
        """Valid hourly lower bounds on the increments of configuration k (exact where known)."""
        c = self.configurations[k]
        ex = self.exact[k]
        size = len(self.pool.get(c["branches"], {"lam": []})["lam"])
        if self._bound_size.get(k) != size:
            wh = self.week_hours(c["week"])
            lb = self.bound[k]
            if size:
                lb = np.maximum(lb, self.lagrangian(c["branches"], wh) - self.base_arr[wh])
            self._bound_cache[k] = lb
            self._bound_size[k] = size
        return np.where(np.isnan(ex), self._bound_cache[k], ex)

    def solve_some(self, k, unknown, m):
        """Solve m unknown hours of set k, each farthest in net load from the solved ones."""
        c = self.configurations[k]
        wh = self.week_hours(c["week"])
        nl = self.d.net_load[wh]
        solved = [n for n in range(len(wh)) if (int(wh[n]), c["branches"]) in self.lp_cache]
        pool = list(unknown)
        for _ in range(m):
            if solved:
                dist = np.min(np.abs(nl[pool][:, None] - nl[solved][None, :]), axis=1)
                n = pool[int(dist.argmax())]
            else:
                n = pool[int(np.argmax(nl[pool]))]
            pool.remove(n)
            solved.append(n)
            v = self.lp(int(wh[n]), c["branches"])
            if v is None:
                return False
            self.exact[k][n] = v - self.base[int(wh[n])]
        return True

    def lower_prices(self):
        return np.array([self.hour_bounds(k).sum() for k in range(len(self.configurations))])

    def sample_duals(self, per_week=3):
        """Solve each set's LP at a few congested hours of its week to seed the dual pool."""
        for t in self.weeks:
            wh = self.week_hours(t)
            cong = [int(h) for h in wh if not self.uncongested[int(h)]]
            if not cong:
                continue
            cong.sort(key=lambda h: self.d.demand[h].sum())
            pick = sorted({cong[int(round(q * (len(cong) - 1)))] for q in np.linspace(0, 1, per_week)})
            for k, c in enumerate(self.configurations):
                if c["week"] != t or not c["branches"] or self.upper[self.zoff + k] == 0:
                    continue
                for h in pick:
                    n = h - int(wh[0])
                    if not np.isnan(self.exact[k][n]):
                        continue
                    v = self.lp(h, c["branches"])
                    if v is None:
                        self.upper[self.zoff + k] = 0
                        break
                    self.exact[k][n] = v - self.base[h]

    def solve_prices(self, prices, time_limit=300, gap=1e-9):
        self.objective[:] = 0
        self.objective[self.zoff:] = prices / self.scale
        report, starts = self.solve(time_limit=time_limit, relative_gap=gap)
        return report, starts

    def chosen(self, starts):
        out = []
        for t in self.weeks:
            act = tuple(sorted(j["branch_id"] for j in self.jobs
                               if starts[j["job_id"]] <= t < starts[j["job_id"]] + j["duration_weeks"]))
            out.append(next(k for k, c in enumerate(self.configurations) if c["week"] == t and c["branches"] == act))
        return out

    def lps_used(self):
        return len(self.lp_cache)


# ----- certified lazy loop -------------------------------------------------------------------
def certified(model, tol_usd=1.0, max_iter=5000, max_seconds=1800, batch=None, log=print):
    """Lazy exact pricing. batch=None replays each chosen set on all its unknown hours;
    batch=m solves only m unknown hours per chosen set per iteration (farthest in net load
    from the hours already solved for that set), so duals tighten bounds before the
    replay. The loop stops when the MILP on lower-bound prices picks a fully exact
    calendar whose cost is within tol_usd of the bound."""
    history = []
    best = (np.inf, None)
    lb = -np.inf
    started = time.perf_counter()
    for it in range(1, max_iter + 1):
        prices = model.lower_prices()
        report, starts = model.solve_prices(prices)
        if starts is None:
            raise RuntimeError(f"MILP failed: {report['message']}")
        # Valid bound: the MILP dual bound on lower-bound prices (HiGHS gap 1e-9).
        bound = report["lower_bound_incremental_usd"]
        if bound is None:
            bound = report["incumbent_incremental_usd"]
        lb = max(lb, bound)
        feasible = True
        timed_out = time.perf_counter() - started > max_seconds
        for k in model.chosen(starts):
            unknown = np.flatnonzero(np.isnan(model.exact[k]))
            if batch is None or len(unknown) <= batch or timed_out:
                ok = model.make_exact(k)
            else:
                ok = model.solve_some(k, unknown, batch)
                feasible = False  # calendar not yet fully exact
            if not ok:
                model.upper[model.zoff + k] = 0  # electrically infeasible set, removed for good
                feasible = False
        if feasible:
            cost = sum(np.sum(model.exact[k]) for k in model.chosen(starts))
            if cost < best[0]:
                best = (cost, dict(starts))
        history.append({"iteration": it, "lower_bound_usd": lb,
                        "incumbent_usd": best[0] if np.isfinite(best[0]) else None,
                        "priced_usd": report["incumbent_incremental_usd"],
                        "calendar_feasible": feasible, "lps": model.lps_used()})
        log(f"  it {it}: LB {lb:,.0f} UB {best[0]:,.0f} LPs {model.lps_used()}")
        if best[0] - lb <= tol_usd:
            break
        if timed_out:
            log("  time limit reached")
            break
    return {"cost_usd": best[0], "starts": best[1], "lower_bound_usd": lb, "timed_out": timed_out, "iterations": len(history),
            "history": history}


# ----- heuristic: sampled hours with control-variate correction -------------------------------
def sampled(model, add_per_week=3, tol_usd=100.0, max_iter=40, log=print):
    """The starting idea of this extension: adaptive hour samples, no lower bound.

    Each week t has a sample H_t, initially its three representative hours. Every
    week hour is assigned to the sampled hour nearest in net load, and w_h counts
    the hours assigned to h (sum 168). A set is priced on increments only,
    sum_{h in H_t} w_h [c_h(S) - c_h(empty)], which is the control-variate form:
    the intact cost is exact on all hours, so only the outage effect is sampled.
    Iteration 1 therefore reproduces the three-hour configuration MILP. We replay the
    chosen calendar exactly (one set per week), add to H_t the hours whose exact
    increment deviates most from the value their sample point assigned them,
    re-price only the changed weeks, and stop when the calendar repeats or the
    realized-minus-priced error falls below tol_usd. Zero certificates from the
    screening replace an LP whenever they apply.
    """
    d = model.d
    sample = {}
    for r in d.reps:
        if int(r["week"]) in model.week_position:
            sample.setdefault(int(r["week"]), []).append(int(r["hour_index"]))

    def assignment(t):
        wh = model.week_hours(t)
        hs = np.array(sample[t])
        near = np.abs(d.net_load[wh][:, None] - d.net_load[hs][None, :]).argmin(axis=1)
        return hs, near

    history, best, seen = [], (np.inf, None), set()
    prices = np.zeros(len(model.configurations))
    dirty = set(model.weeks)
    for it in range(1, max_iter + 1):
        for k, c in enumerate(model.configurations):
            if c["week"] not in dirty or model.upper[model.zoff + k] == 0:
                continue
            hs, near = assignment(c["week"])
            w = np.bincount(near, minlength=len(hs))
            start = int(model.week_hours(c["week"])[0])
            tot = 0.0
            for h, wt in zip(hs, w):
                n = int(h) - start
                if np.isnan(model.exact[k][n]):
                    v = model.lp(int(h), c["branches"])
                    if v is None:
                        model.upper[model.zoff + k] = 0
                        break
                    model.exact[k][n] = v - model.base[int(h)]
                tot += wt * model.exact[k][n]
            prices[k] = tot
        dirty = set()
        report, starts = model.solve_prices(prices)
        priced = report["incumbent_incremental_usd"]
        realized, err, feasible = 0.0, 0.0, True
        for k in model.chosen(starts):
            c = model.configurations[k]
            if not model.make_exact(k):
                model.upper[model.zoff + k] = 0
                feasible = False
                dirty.add(c["week"])
                continue
            realized += model.exact[k].sum()
            err += abs(model.exact[k].sum() - prices[k])
            hs, near = assignment(c["week"])
            start = int(model.week_hours(c["week"])[0])
            assigned = model.exact[k][hs[near] - start]
            order = np.argsort(-np.abs(model.exact[k] - assigned))
            added = 0
            for n in order[:add_per_week]:
                if abs(model.exact[k][n] - assigned[n]) > 1e-6 and start + int(n) not in sample[c["week"]]:
                    sample[c["week"]].append(start + int(n))
                    added += 1
            if added:
                dirty.add(c["week"])
        key = tuple(sorted(starts.items()))
        if feasible and realized < best[0]:
            best = (realized, dict(starts))
        history.append({"iteration": it, "priced_usd": priced, "realized_usd": realized if feasible else None,
                        "abs_error_usd": err, "lps": model.lps_used(),
                        "sample_hours": sum(len(v) for v in sample.values())})
        log(f"  it {it}: priced {priced:,.0f} realized {realized:,.0f} err {err:,.0f} LPs {model.lps_used()}")
        if feasible and (err <= tol_usd or key in seen):
            break
        seen.add(key)
    return {"cost_usd": best[0], "starts": best[1], "iterations": len(history), "history": history,
            "first_calendar_usd": history[0]["realized_usd"]}


def run_instance(name, mode="certified", processed="data/processed", per_week=3, batch=8, log=print):
    t0 = time.perf_counter()
    model = HourGenerationModel(Path("data/instances") / name, processed)
    model.screen()
    log(f"{name}: {len(model.configurations)} sets, {model.baseline_lps} baseline LPs, "
        f"{sum(model.uncongested.values())} uncongested hours, {model.screen_zero} zero certificates "
        f"({time.perf_counter() - t0:.0f}s)")
    pairs = sum(len(model.week_hours(c["week"])) for c in model.configurations)
    nonempty_pairs = sum(HOURS_PER_WEEK for c in model.configurations if c["branches"])
    after_screen = model.lps_used()
    if mode in ("certified", "batched"):
        batch = batch if mode == "batched" else None
        model.sample_duals(per_week)
        after_sample = model.lps_used()
        log(f"  sampled {after_sample - after_screen} LPs; worst own-hour dual gap "
            f"{max(model.dual_checks):.2e} USD/h ({time.perf_counter() - t0:.0f}s)")
        out = certified(model, batch=batch, log=log)
    else:
        after_sample = after_screen
        out = sampled(model, log=log)
    row = {"instance": name, "mode": mode, "configurations": len(model.configurations),
           "full_hour_pairs": pairs, "nonempty_pairs": nonempty_pairs,
           "active_hours": model.baseline_lps,
           "uncongested_hours": int(sum(model.uncongested.values())),
           "zero_certificates": model.screen_zero, "lps_after_screen": after_screen,
           "lps_after_sample": after_sample, "sample_hours_per_week": per_week, "batch": batch,
           "lps_total": model.lps_used(), "lps_outage": model.lps_used() - model.baseline_lps,
           "iterations": out["iterations"], "cost_usd": out["cost_usd"],
           "lower_bound_usd": out.get("lower_bound_usd"), "calendar": out["starts"],
           "seconds": time.perf_counter() - t0, "history": out["history"]}
    # Independent full-year replay of the returned calendar (all 8,736 hours, fresh LP oracle).
    ver = model.evaluate(out["starts"], full_hours=True)
    row["replay_year_usd"] = ver["incremental_cost_usd"]
    row["replay_shed_mwh"] = ver["shed_mwh"]
    log(f"{name} {mode}: cost {out['cost_usd']:,.2f} replay {ver['incremental_cost_usd']:,.2f} "
        f"LB {row['lower_bound_usd']} LPs {row['lps_total']} in {row['seconds']:.0f}s")
    return row


NARROW = ["s42_j10_k1_narrow", "s42_j10_k2_narrow", "s43_j10_k1_narrow",
          "s43_j10_k2_narrow", "s44_j10_k1_narrow", "s44_j10_k2_narrow"]


WIDE = "s42_j10_k2_wide"
MODES = ("certified", "batched", "sampled")


def summarize():
    """Collect per-instance runs and the reference results into summary.json."""
    full = {r["instance"]: r for r in json.loads(Path("results/sensitivity_full_hour/summary.json").read_text())["rows"]}
    rep = {r["instance"]: r for r in json.loads(Path("results/sensitivity/summary.json").read_text())["rows"]}
    rows = []
    for name in NARROW + [WIDE]:
        row = {"instance": name,
               "three_hour_calendar_year_usd": rep[name]["network_milp_year_usd"],
               "three_hour_configurations": rep[name]["configurations"],
               "separable_milp_year_usd": rep[name]["separable_milp_year_usd"]}
        if name in full:
            row.update(full_hour_optimum_usd=full[name]["network_year_usd"], full_hour_lps=full[name]["pricing_lps"],
                       full_hour_pricing_seconds=full[name]["pricing_seconds"])
        for mode in MODES:
            f = OUT / f"{name}_{mode}.json"
            if f.exists():
                r = json.loads(f.read_text())
                row[mode] = {k: v for k, v in r.items() if k not in ("history", "calendar", "instance", "mode")}
                row[mode]["calendar"] = r["calendar"]
                if "full_hour_optimum_usd" in row:
                    row[mode]["gap_to_full_hour_optimum_usd"] = r["cost_usd"] - row["full_hour_optimum_usd"]
                    row[mode]["lp_fraction_of_full_hour"] = r["lps_total"] / row["full_hour_lps"]
        rows.append(row)
    write_json(OUT / "summary.json", {
        "note": ("USD above the intact network over all 8,736 hours of 2020 (source-local time). "
                 "lps_total counts distinct (hour, outage set) dispatch LPs solved by the method, "
                 "including one intact LP per active-week hour; the independent replay is not counted. "
                 "full_hour_lps is the full-hour pricing count from results/sensitivity_full_hour."),
        "rows": rows})
    return rows


def main(argv):
    OUT.mkdir(parents=True, exist_ok=True)
    args = argv[1:]
    modes = list(MODES)
    if args and args[0] in MODES + ("summary",):
        modes = [args.pop(0)]
    if modes == ["summary"]:
        summarize()
        return
    # Default: all three variants on the six narrow instances, the batched one on the wide instance.
    jobs = ([(n, m) for m in modes for n in args] if args else
            [(n, m) for m in modes for n in NARROW] + ([(WIDE, "batched")] if "batched" in modes else []))
    for name, mode in jobs:
        row = run_instance(name, mode)
        write_json(OUT / f"{name}_{mode}.json", row)
    summarize()


if __name__ == "__main__":
    main(sys.argv)
