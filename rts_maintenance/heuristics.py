"""Constructive comparators for the weekly maintenance problem.

Three one-pass rules place jobs without backtracking:

* ``edd``: earliest-due-date order, earliest start that crews and conflicts allow.
  A pure dispatching rule that never looks at cost.
* ``separable_greedy``: least-slack order, cheapest start under single-outage
  (separable) costs, subject to crews and conflicts.
* ``network_greedy``: least-slack order, cheapest start under the marginal joint
  configuration cost Q_t(S + j) - Q_t(S), using the exact configuration table.
  A start is allowed only if every week it touches stays a priced (crew-,
  conflict- and electrically feasible) configuration. The final report does not
  discuss this rule; it stays because the tracked results (heuristics,
  sensitivity, local_search and stochastic) include its calendars.

Each calendar is then priced on the representative hours and on all 8,736 hours
with the same fixed-outage LPs as the MILPs, so the comparison is like for like.
"""
import json
import time
from collections import Counter
from pathlib import Path

from .benchmarks import ensure_screening
from .configuration import ConfigurationModel
from .io import read_csv, write_csv, write_json

RULES = ("edd", "separable_greedy", "network_greedy")


def _starts(job):
    return range(job["release_week"], job["deadline_week"] - job["duration_weeks"] + 2)


def _calendar_ok(model, active, i, s):
    """Crew and conflict check for adding job i at start s to the partial calendar."""
    job = model.jobs[i]
    for t in range(s, s + job["duration_weeks"]):
        members = active.get(t, set()) | {i}
        use = Counter()
        for k in members:
            use[model.jobs[k]["crew_area"]] += model.jobs[k]["crew_demand"]
        if any(v > model.crews[(a, t)] for a, v in use.items()):
            return False
        ids = {model.jobs[k]["job_id"] for k in members}
        if any(p["job_1"] in ids and p["job_2"] in ids for p in model.conflicts):
            return False
    return True


def construct(model, rule, separable_costs):
    jobs = model.jobs
    table = {(c["week"], frozenset(c["jobs"])): c["incremental_usd"] for c in model.configurations}
    if rule == "edd":
        order = sorted(range(len(jobs)), key=lambda i: (jobs[i]["deadline_week"], jobs[i]["release_week"], jobs[i]["job_id"]))
    else:
        order = sorted(range(len(jobs)), key=lambda i: (len(_starts(jobs[i])), jobs[i]["deadline_week"], jobs[i]["job_id"]))
    active, starts = {}, {}
    for i in order:
        job, best = jobs[i], None
        for s in _starts(job):
            if not _calendar_ok(model, active, i, s):
                continue
            weeks = range(s, s + job["duration_weeks"])
            if rule == "edd":
                cost = 0.0
            elif rule == "separable_greedy":
                cost = separable_costs[(job["job_id"], s)]
            else:
                keys = [((t, frozenset(active.get(t, set()) | {i})), (t, frozenset(active.get(t, set())))) for t in weeks]
                if any(new not in table for new, _ in keys):
                    continue
                cost = sum(table[new] - table[old] for new, old in keys)
            if best is None or cost < best[0] - 1e-9:
                best = (cost, s)
            if rule == "edd":
                break
        if best is None:
            return None, job["job_id"]
        starts[job["job_id"]] = best[1]
        for t in range(best[1], best[1] + job["duration_weeks"]):
            active.setdefault(t, set()).add(i)
    return starts, None


def _evaluate(model, starts, full):
    try:
        out = model.evaluate(starts, full_hours=full)
        return {k: v for k, v in out.items() if k != "weekly"}
    except RuntimeError as exc:
        if "infeasible" not in str(exc).lower():
            raise
        return {"network_feasible": False, "reason": str(exc)}


def run_heuristics(jobs=(10, 20, 30), processed="data/processed", output="results/heuristics", full_hours=True):
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    cases = []
    for n in jobs:
        instance, screening = ensure_screening(n, processed)
        t0 = time.perf_counter()
        model = ConfigurationModel(instance, processed, screening)
        pricing = time.perf_counter() - t0
        sep = {(r["job_id"], int(r["start_week"])): float(r["incremental_cost_usd"])
               for r in read_csv(Path(screening) / "separable_start_costs.csv")}
        case = {"jobs": n, "instance_id": Path(instance).name, "configuration_pricing_seconds": pricing,
                "weekly_configurations": len(model.configurations), "rules": {}}
        for rule in RULES:
            t1 = time.perf_counter()
            starts, failed = construct(model, rule, sep)
            seconds = time.perf_counter() - t1
            record = {"construction_seconds": seconds, "failed_job": failed}
            if starts is not None:
                write_csv(out / f"j{n}_{rule}_calendar.csv", model.calendar_rows(starts))
                record["representative_evaluation"] = _evaluate(model, starts, False)
                if full_hours:
                    print(f"{n} jobs, {rule}: full-hour replay", flush=True)
                    record["full_hour_evaluation"] = _evaluate(model, starts, True)
            case["rules"][rule] = record
            print(json.dumps({"jobs": n, "rule": rule, "failed_job": failed,
                              "rep": record.get("representative_evaluation", {}).get("incremental_cost_usd"),
                              "full": record.get("full_hour_evaluation", {}).get("incremental_cost_usd")}), flush=True)
        cases.append(case)
        write_json(out / "summary.json", {"cases": cases, "rules": RULES,
                   "note": "one-pass constructive rules, no backtracking; costs in USD above the intact network"})
    return {"cases": [{"jobs": c["jobs"], "rules": {r: v.get("full_hour_evaluation", {}).get("incremental_cost_usd")
                                                     for r, v in c["rules"].items()}} for c in cases]}
