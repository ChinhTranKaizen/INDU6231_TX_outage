"""Extension: calendars under job overruns, and a one-week buffer as a robust rule.

Assumption (stated, not estimated from data): each job overruns independently by
+1 week with probability 0.20 and by +2 weeks with probability 0.05 (no overrun
with probability 0.75). Start weeks stay as planned; the overrun only extends the
outage. Each realized weekly outage set is priced on all 168 hours of that week
with the lossless DC dispatch LP, cached by (week, set). A week whose realized
set has no zero-shed dispatch is "electrically infeasible"; its cost is reported
separately with load shed priced at the model's VOLL.

Robust variant: the configuration MILP gets one buffer week after every job. The
job's crew stays reserved in the buffer week, and a job on a parallel circuit
(same bus pair) cannot start in that week.

Run:  python -m rts_maintenance.ext_stochastic robust_full   (full-hour buffered MILPs, slow)
      python -m rts_maintenance.ext_stochastic               (scenarios, pricing, summary.json)
      python -m rts_maintenance.ext_stochastic scenarios     (only count the distinct weekly sets)
The default run reads the robust_full calendars from robust_full_solver.json when present.
Priced weeks are cached in data/cache/stochastic/price_cache.pkl.
"""
import json
import pickle
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

from .configuration import ConfigurationModel
from .io import read_csv, write_json
from .power import Dispatch

INSTANCE = "data/instances/s42_j10_k2_narrow"
SCREENING = "data/screening/core10"
PROCESSED = "data/processed"
OUT = Path("results/extensions/stochastic")
CACHE = Path("data/cache/stochastic")
P_OVERRUN = {1: 0.20, 2: 0.05}
N_SCENARIOS, SEED = 500, 20261201
HOURS_PER_WEEK = 168


def read_calendar(path):
    return {r["job_id"]: int(r["start_week"]) for r in read_csv(path)}


def nominal_calendars():
    cal = {"rep_network_milp": read_calendar("results/core10_configuration/calendar.csv"),
           "separable_milp": read_calendar("results/core10/separable_calendar.csv")}
    full = json.loads(Path("results/sensitivity_full_hour/summary.json").read_text())
    cal["full_hour_network_milp"] = next(r["network_calendar"] for r in full["rows"] if r["instance"] == "s42_j10_k2_narrow")
    for rule in ("edd", "separable_greedy", "network_greedy"):
        cal[f"heur_{rule}"] = read_calendar(f"results/heuristics/j10_{rule}_calendar.csv")
    return cal


def draw_scenarios(n_jobs, n=N_SCENARIOS, seed=SEED):
    rng = np.random.default_rng(seed)
    u = rng.random((n, n_jobs))
    return np.where(u < P_OVERRUN[2], 2, np.where(u < P_OVERRUN[2] + P_OVERRUN[1], 1, 0))  # delays[n, job]


def realize(jobs, crews, conflicts, starts, delays):
    """Weekly sets (week -> sorted job ids) plus crew, conflict and deadline flags."""
    active = {}
    miss = False
    for i, job in enumerate(jobs):
        s, p = starts[job["job_id"]], job["duration_weeks"] + int(delays[i])
        if s + p - 1 > job["deadline_week"]:
            miss = True
        for t in range(s, min(s + p, 52 + 1)):
            active.setdefault(t, []).append(job["job_id"])
    by_id = {j["job_id"]: j for j in jobs}
    crew_weeks = conflict_weeks = 0
    for t, names in active.items():
        use = Counter()
        for n in names:
            use[by_id[n]["crew_area"]] += by_id[n]["crew_demand"]
        if any(v > crews[(a, t)] for a, v in use.items()):
            crew_weeks += 1
        if any(c["job_1"] in names and c["job_2"] in names for c in conflicts):
            conflict_weeks += 1
    sets = {t: tuple(sorted(v)) for t, v in active.items()}
    return sets, {"deadline_miss": miss, "crew_violation_weeks": crew_weeks, "conflict_weeks": conflict_weeks}


class Pricer:
    """Full-year price of (week, job set); each cell is 168 hourly LPs, cached on disk."""

    def __init__(self, dispatch, branch_of, cache_path):
        self.d, self.branch_of, self.path = dispatch, branch_of, Path(cache_path)
        self.base_hour = {}
        self.cache = pickle.loads(self.path.read_bytes()) if self.path.exists() else {}
        self.lps = 0

    def base(self, h):
        if h not in self.base_hour:
            self.base_hour[h] = self.d.solve(h, (), allow_shedding=False)["objective_usd_per_hour"]
        return self.base_hour[h]

    def week(self, t, jobset):
        """(feasible_cost_usd or None, shed_priced_cost_usd, shed_mwh)."""
        key = (t, jobset)
        if key in self.cache:
            return self.cache[key]
        outages = [self.branch_of[j] for j in jobset]
        hours = range((t - 1) * HOURS_PER_WEEK, t * HOURS_PER_WEEK)
        cost, feasible = 0.0, True
        for h in hours:
            try:
                cost += self.d.solve(h, outages, allow_shedding=False)["objective_usd_per_hour"] - self.base(h)
                self.lps += 1
            except RuntimeError as exc:
                if "infeasible" not in str(exc).lower():
                    raise
                feasible = False
                break
        if feasible:
            result = (cost, cost, 0.0)
        else:
            shed_cost, shed = 0.0, 0.0
            for h in hours:
                out = self.d.solve(h, outages, allow_shedding=True)
                shed_cost += out["objective_usd_per_hour"] - self.base(h)
                shed += out["shed_mw"]
                self.lps += 1
            result = (None, shed_cost, shed)
        self.cache[key] = result
        return result

    def save(self):
        self.path.write_bytes(pickle.dumps(self.cache))


def add_buffer_rows(model, buffer=1):
    """Reserve crews for `buffer` extra weeks after each job and block parallel starts in them."""
    branches = {b["branch_id"]: b for b in model.d.branches}
    pair = lambda i: (branches[model.jobs[i]["branch_id"]]["from_bus"], branches[model.jobs[i]["branch_id"]]["to_bus"])
    for t in range(1, 53):
        for area in (1, 2, 3):
            entries = [(k, model.jobs[i]["crew_demand"]) for k, (i, s) in enumerate(model.starts)
                       if model.jobs[i]["crew_area"] == area and s <= t < s + model.jobs[i]["duration_weeks"] + buffer]
            if entries:
                model.rows.add(entries, upper=model.crews[(area, t)])
    index = {(i, s): k for k, (i, s) in enumerate(model.starts)}
    parallel = [(i, j) for i in range(len(model.jobs)) for j in range(len(model.jobs)) if i != j and pair(i) == pair(j)]
    for i, j in parallel:  # j may not start in any buffer week of i
        for (a, s), k in index.items():
            if a != i:
                continue
            for w in range(s + model.jobs[i]["duration_weeks"], s + model.jobs[i]["duration_weeks"] + buffer):
                if (j, w) in index:
                    model.rows.add([(k, 1), (index[(j, w)], 1)], upper=1)
    model.constraint = model.rows.constraint(model.nvars)
    return parallel


def tighten_deadlines(model, buffer=1):
    """Variant: the buffer week must also fit inside the job's window (finish + buffer <= deadline)."""
    for k, (i, s) in enumerate(model.starts):
        if s + model.jobs[i]["duration_weeks"] - 1 + buffer > model.jobs[i]["deadline_week"]:
            model.upper[k] = 0


def buffer_ok(model, starts, buffer=1):
    for t in range(1, 53):
        use = Counter()
        for j in model.jobs:
            if starts[j["job_id"]] <= t < starts[j["job_id"]] + j["duration_weeks"] + buffer:
                use[j["crew_area"]] += j["crew_demand"]
        if any(v > model.crews[(a, t)] for a, v in use.items()):
            return False
    return True


def summarize(name, starts, scen, jobs, crews, conflicts, pricer, table):
    costs, shed_costs, infeasible, crew, miss, unpriced, crew_weeks, shed_mwh = [], [], [], [], [], [], [], []
    for delays in scen:
        sets, flags = realize(jobs, crews, conflicts, starts, delays)
        feas_cost, total_cost, bad, unp, mwh = 0.0, 0.0, 0, 0, 0.0
        for t, jobset in sets.items():
            c, cs, sh = pricer.week(t, jobset)
            if c is None:
                bad += 1
            else:
                feas_cost += c
            total_cost += cs
            mwh += sh
            if (t, frozenset(jobs_idx(jobs, jobset))) not in table:
                unp += 1
        costs.append(feas_cost)
        shed_costs.append(total_cost)
        infeasible.append(bad > 0)
        crew.append(flags["crew_violation_weeks"] > 0)
        crew_weeks.append(flags["crew_violation_weeks"])
        miss.append(flags["deadline_miss"])
        unpriced.append(unp)
        shed_mwh.append(mwh)
    nominal_sets, _ = realize(jobs, crews, conflicts, starts, np.zeros(len(jobs), dtype=int))
    nominal = sum(pricer.week(t, s)[0] for t, s in nominal_sets.items())
    costs, shed_costs = np.array(costs), np.array(shed_costs)
    return {"calendar": name, "nominal_usd": nominal,
            "expected_usd_feasible_weeks": float(costs.mean()),
            "se_expected_usd": float(costs.std(ddof=1) / np.sqrt(len(costs))),
            "overrun_penalty_usd": float(costs.mean() - nominal), "p95_usd_feasible_weeks": float(np.percentile(costs, 95)),
            "expected_usd_with_shed": float(shed_costs.mean()), "p95_usd_with_shed": float(np.percentile(shed_costs, 95)),
            "p_infeasible_week": float(np.mean(infeasible)), "p_crew_violation": float(np.mean(crew)),
            "p_deadline_miss": float(np.mean(miss)), "mean_crew_violation_weeks": float(np.mean(crew_weeks)),
            "mean_unpriced_weeks": float(np.mean(unpriced)), "mean_shed_mwh": float(np.mean(shed_mwh)),
            "p_any_failure": float(np.mean(np.array(infeasible) | np.array(crew) | np.array(miss)))}


def jobs_idx(jobs, jobset):
    pos = {j["job_id"]: i for i, j in enumerate(jobs)}
    return [pos[n] for n in jobset]


def distinct_sets(calendars, scen, jobs, crews, conflicts):
    cells = {}
    for name, starts in calendars.items():
        s = set()
        for delays in scen:
            s.update(realize(jobs, crews, conflicts, starts, delays)[0].items())
        s.update(realize(jobs, crews, conflicts, starts, np.zeros(len(jobs), dtype=int))[0].items())
        cells[name] = s
    return cells


def load_context():
    model = ConfigurationModel(INSTANCE, PROCESSED, SCREENING)
    return model


def run(stage="all"):
    OUT.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    model = load_context()
    jobs, crews, conflicts = model.jobs, model.crews, model.conflicts
    table = {(c["week"], frozenset(c["jobs"])) for c in model.configurations}
    calendars = nominal_calendars()
    # Robust variant on representative-hour pricing: same model, buffer rows added after the nominal solve.
    nominal_report, nominal_starts = model.solve(time_limit=120)
    assert nominal_starts == calendars["rep_network_milp"], "representative MILP calendar changed"
    parallel = add_buffer_rows(model, 1)
    robust_report, robust_starts = model.solve(time_limit=120)
    assert buffer_ok(model, robust_starts), "buffered calendar violates buffer crews"
    calendars["robust_buffer_rep"] = robust_starts
    robust_pairs = {"parallel_pairs": [[model.jobs[i]["job_id"], model.jobs[j]["job_id"]] for i, j in parallel],
                    "robust_rep_status": robust_report["status"], "robust_rep_gap": robust_report["reported_mip_gap"],
                    "nominal_rep_status": nominal_report["status"], "nominal_rep_gap": nominal_report["reported_mip_gap"],
                    "buffer_minus_nominal_rep_objective_usd": robust_report["incumbent_incremental_usd"] - nominal_report["incumbent_incremental_usd"]}
    tighten_deadlines(model, 1)
    window_report, window_starts = model.solve(time_limit=120)
    robust_pairs["window_buffer_rep_status"] = window_report["status"]
    if window_starts is not None:
        calendars["robust_window_rep"] = window_starts
        robust_pairs["window_buffer_rep_minus_nominal_objective_usd"] = window_report["incumbent_incremental_usd"] - nominal_report["incumbent_incremental_usd"]
    extra = OUT / "robust_full_solver.json"
    if extra.exists():
        saved = json.loads(extra.read_text())
        calendars["robust_buffer_full"] = saved["buffer_calendar"]
        if saved.get("window_calendar"):
            calendars["robust_window_full"] = saved["window_calendar"]
    scen = draw_scenarios(len(jobs))
    cells = distinct_sets(calendars, scen, jobs, crews, conflicts)
    union = set().union(*cells.values())
    print("distinct (week,set) cells per calendar:", {k: len(v) for k, v in cells.items()}, "union", len(union), flush=True)
    if stage == "scenarios":
        return
    pricer = Pricer(Dispatch(PROCESSED), {j["job_id"]: j["branch_id"] for j in jobs}, CACHE / "price_cache.pkl")
    todo = sorted(union - set(pricer.cache))
    print("to price:", len(todo), flush=True)
    for n, (t, s) in enumerate(todo, 1):
        pricer.week(t, s)
        if n % 50 == 0:
            pricer.save()
            print(f"priced {n}/{len(todo)}  {time.perf_counter() - started:.0f}s  LPs {pricer.lps}", flush=True)
    pricer.save()
    rows = [summarize(name, st, scen, jobs, crews, conflicts, pricer, table) for name, st in calendars.items()]
    write_json(OUT / "summary.json", {"assumption": "each job overruns +1 week w.p. 0.20, +2 weeks w.p. 0.05, independent; starts fixed",
                                       "scenarios": N_SCENARIOS, "seed": SEED, "pricing": "all 168 hours of each realized week (full-year hours)",
                                       "calendars": calendars, "rows": rows, "robust": robust_pairs,
                                       "distinct_cells": {k: len(v) for k, v in cells.items()}, "cells_union": len(union),
                                       "seconds": time.perf_counter() - started})
    for r in rows:
        print(json.dumps({k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()}), flush=True)


def robust_full():
    """Full-hour-priced configuration MILP with and without the buffer (slow: ~100k LPs)."""
    model = ConfigurationModel(INSTANCE, PROCESSED, SCREENING, full_hour_pricing=True)
    rep0, s0 = model.solve(time_limit=600)
    add_buffer_rows(model, 1)
    rep1, s1 = model.solve(time_limit=600)
    assert buffer_ok(model, s1)
    tighten_deadlines(model, 1)
    rep2, s2 = model.solve(time_limit=600)
    write_json(OUT / "robust_full_solver.json", {"nominal_calendar": s0, "buffer_calendar": s1,
               "nominal_objective_usd": rep0["incumbent_incremental_usd"], "buffer_objective_usd": rep1["incumbent_incremental_usd"],
               "nominal_gap": rep0["reported_mip_gap"], "buffer_gap": rep1["reported_mip_gap"],
               "window_calendar": s2, "window_objective_usd": rep2["incumbent_incremental_usd"], "window_status": rep2["status"]})
    print(json.dumps({"nominal": rep0["incumbent_incremental_usd"], "buffer": rep1["incumbent_incremental_usd"]}))


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else "all"
    if stage == "robust_full":
        robust_full()
    else:
        run(stage)
