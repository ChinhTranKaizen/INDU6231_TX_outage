"""Seed, crew and window sensitivity on the 10-job instances.

For each instance: screen single outages, solve the separable and the exact
configuration MILPs, build the three heuristic calendars, and replay every
calendar on the representative hours and on all 8,736 hours.
"""
import json
import time
from pathlib import Path

from .configuration import ConfigurationModel
from .heuristics import RULES, _evaluate, construct
from .io import read_csv, write_csv, write_json
from .power import screen
from .scheduling import ScheduleModel


def run_sensitivity(seeds=(42, 43, 44), crews=(1, 2), windows=("narrow", "wide"), jobs=10,
                    processed="data/processed", output="results/sensitivity", time_limit=120):
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for seed in seeds:
        for k in crews:
            for w in windows:
                name = f"s{seed}_j{jobs}_k{k}_{w}"
                instance, screening = Path("data/instances") / name, Path("data/screening") / name
                started = time.perf_counter()
                if not (screening / "screening_report.json").exists():
                    screen(instance, processed, screening)
                sep = ScheduleModel(instance, processed, screening, network=False)
                sep_report, sep_starts = sep.solve(time_limit=time_limit)
                model = ConfigurationModel(instance, processed, screening)
                report, starts = model.solve(time_limit=time_limit)
                costs = {(r["job_id"], int(r["start_week"])): float(r["incremental_cost_usd"])
                         for r in read_csv(screening / "separable_start_costs.csv")}
                calendars = {"network_milp": starts, "separable_milp": sep_starts}
                for rule in RULES:
                    calendars[rule] = construct(model, rule, costs)[0]
                row = {"instance": name, "seed": seed, "crews": k, "windows": w,
                       "configurations": len(model.configurations),
                       "pricing_seconds": model.preprocessing_seconds,
                       "network_status": report["status"], "network_mip_gap": report["reported_mip_gap"],
                       "network_solve_seconds": report["solve_seconds"],
                       "separable_status": sep_report["status"]}
                for label, cal in calendars.items():
                    if cal is None:
                        row[f"{label}_year_usd"] = row[f"{label}_rep_usd"] = None
                        continue
                    write_csv(out / f"{name}_{label}_calendar.csv", model.calendar_rows(cal))
                    rep, full = _evaluate(model, cal, False), _evaluate(model, cal, True)
                    row[f"{label}_rep_usd"] = rep.get("incremental_cost_usd")
                    row[f"{label}_year_usd"] = full.get("incremental_cost_usd")
                row["seconds"] = time.perf_counter() - started
                rows.append(row)
                print(json.dumps({k2: (round(v) if isinstance(v, float) else v) for k2, v in row.items()}), flush=True)
                write_csv(out / "summary.csv", rows)
                write_json(out / "summary.json", {"rows": rows, "jobs": jobs,
                           "note": "USD above the intact network; year = all 8,736 hours"})
    return {"instances": len(rows)}


def _full_hour_case(name, processed, time_limit):
    """Exact full-year configuration MILP and its separable counterpart on one instance."""
    instance, screening = Path("data/instances") / name, Path("data/screening") / name
    model = ConfigurationModel(instance, processed, screening, full_hour_pricing=True)
    net_report, net_starts = model.solve(time_limit=time_limit)
    # Separable costs on the same full-hour table: a weekly set costs the sum of
    # its single-outage increments. Same calendar constraints and same set list.
    single = {(c["week"], c["jobs"][0]): c["incremental_usd"] for c in model.configurations if len(c["jobs"]) == 1}
    joint = model.objective.copy()
    first = model.nvars - len(model.configurations)
    for k, c in enumerate(model.configurations):
        if all((c["week"], i) in single for i in c["jobs"]):
            model.objective[first + k] = sum(single[(c["week"], i)] for i in c["jobs"]) / model.scale
        else:
            model.upper[first + k] = 0
    sep_report, sep_starts = model.solve(time_limit=time_limit)
    model.objective = joint
    row = {"instance": name, "configurations": len(model.configurations),
           "pricing_seconds": model.preprocessing_seconds, "pricing_lps": len(model.oracle_cache),
           "network_status": net_report["status"], "network_mip_gap": net_report["reported_mip_gap"],
           "network_objective_usd": net_report["incumbent_incremental_usd"],
           "separable_status": sep_report["status"]}
    for label, starts in (("network", net_starts), ("separable", sep_starts)):
        full = _evaluate(model, starts, True) if starts is not None else {}
        row[f"{label}_year_usd"] = full.get("incremental_cost_usd")
        if starts is not None:
            row[f"{label}_calendar"] = starts
    if row["network_year_usd"] is not None and abs(row["network_year_usd"] - row["network_objective_usd"]) > 0.05:
        raise RuntimeError(f"{name}: full-hour objective disagrees with the replay")
    return row


def run_full_hour(names, processed="data/processed", output="results/sensitivity_full_hour", time_limit=600, workers=6):
    from concurrent.futures import ProcessPoolExecutor
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(workers) as pool:
        rows = list(pool.map(_full_hour_case, names, [processed] * len(names), [time_limit] * len(names)))
    write_json(out / "summary.json", {"rows": rows, "note": "configuration MILP priced on all 8,736 hours; USD above the intact network"})
    return {"rows": [{k: v for k, v in r.items() if not k.endswith("_calendar")} for r in rows]}
