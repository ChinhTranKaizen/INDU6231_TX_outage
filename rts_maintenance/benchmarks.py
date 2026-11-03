"""Compare larger nested cases with joint-network evaluation and flow-limit audits."""
import json
import time
from pathlib import Path

from .configuration import ConfigurationModel
from .io import digest, read_csv, write_csv, write_json
from .power import screen
from .scheduling import ScheduleModel


def ensure_screening(n, processed="data/processed"):
    instance = Path(f"data/instances/s42_j{n}_k2_narrow")
    target = Path(f"data/screening/core{n}")
    report_path = target / "screening_report.json"
    if report_path.is_file():
        report = json.loads(report_path.read_text())
        if report["instance_manifest_sha256"] == digest(instance / "instance.json"):
            return instance, target
    if n != 20:
        screen(instance, processed, target)
        return instance, target
    # Twenty jobs are an unchanged prefix of the thirty-job case. A single-outage
    # LP depends on the branch and hour, not on which other jobs are requested.
    parent_instance, parent = ensure_screening(30, processed)
    jobs, parent_jobs = read_csv(instance / "jobs.csv"), read_csv(parent_instance / "jobs.csv")
    if jobs != parent_jobs[:20]:
        raise ValueError("Cannot reuse coefficients: jobs are not an unchanged nested prefix")
    ids, branches = {j["job_id"] for j in jobs}, {j["branch_id"] for j in jobs}
    target.mkdir(parents=True, exist_ok=True)
    baseline = read_csv(parent / "baseline_weekly.csv")
    weekly = [r for r in read_csv(parent / "single_outage_weekly.csv") if r["branch_id"] in branches]
    starts = [r for r in read_csv(parent / "separable_start_costs.csv") if r["job_id"] in ids]
    pairs = [r for r in read_csv(parent / "pair_interactions.csv") if r["branch_1"] in branches and r["branch_2"] in branches]
    for name, rows in (("baseline_weekly.csv", baseline), ("single_outage_weekly.csv", weekly),
                       ("separable_start_costs.csv", starts), ("pair_interactions.csv", pairs)):
        write_csv(target / name, rows)
    write_json(report_path, {"instance_id": instance.name, "dispatch_lp_count": 0,
               "processed_manifest_sha256": digest(Path(processed) / "manifest.json"),
               "instance_manifest_sha256": digest(instance / "instance.json"),
               "weekly_single_outage_rows": len(weekly), "start_cost_rows": len(starts),
               "derived_from": str(parent), "parent_report_sha256": digest(parent / "screening_report.json"),
               "derivation": "filtered exact coefficients for verified unchanged nested job prefix; no new LPs"})
    return instance, target


def benchmark_case(n, processed="data/processed", time_limit=120, full_hours=True, disp=False):
    started = time.perf_counter()
    instance, screening = ensure_screening(n, processed)
    output = Path(f"results/core{n}_configuration")
    output.mkdir(parents=True, exist_ok=True)
    sep = ScheduleModel(instance, processed, screening, network=False)
    sep_report, sep_starts = sep.solve(time_limit=time_limit, disp=disp)
    write_json(output / "separable_solver.json", sep_report)
    if sep_starts is None:
        raise RuntimeError("Separable model returned no feasible calendar")
    write_csv(output / "separable_calendar.csv", sep.calendar_rows(sep_starts))
    print(f"{n} jobs: preparing exact weekly configurations", flush=True)
    model = ConfigurationModel(instance, processed, screening)
    print(f"{n} jobs: {len(model.configurations)} configurations prepared in {model.preprocessing_seconds:.2f}s", flush=True)
    report, starts = model.solve(time_limit=time_limit, disp=disp)
    report.update(preprocessing_seconds=model.preprocessing_seconds,
                  feasible_weekly_configurations=len(model.configurations),
                  excluded_electrically_infeasible_configurations=model.infeasible_configurations,
                  preprocessing_dispatch_lps=len(model.oracle_cache))
    write_json(output / "solver.json", report)
    if starts is None:
        write_json(output / "comparison.json", {"instance_id": instance.name, "network_solver": report,
                   "separable_solver": sep_report, "network_incumbent_available": False})
        return {"jobs": n, "has_incumbent": False, "status": report["status"]}
    write_csv(output / "calendar.csv", model.calendar_rows(starts))
    # Keep the complete combination table so preprocessing and its nonadditive
    # costs can be reviewed, not just the solver's final objective.
    write_csv(output / "configuration_costs.csv", [{"week": c["week"], "outage_branches": " ".join(c["branches"]),
              "cost_usd": c["cost_usd"], "incremental_usd": c["incremental_usd"]} for c in model.configurations])
    comparison = {"instance_id": instance.name, "allow_shedding": False,
                  "network_coupled": {"solver": report}, "separable": {"solver": sep_report}}
    for name, calendar in (("network_coupled", starts), ("separable", sep_starts)):
        for resolution, full in (("representative", False), ("full_hour", True)):
            if full and not full_hours:
                continue
            print(f"{n} jobs: validating {name}, {resolution}", flush=True)
            try:
                evaluation = model.evaluate(calendar, full_hours=full, progress=full)
                if name == "network_coupled" and not full and abs(evaluation["incremental_cost_usd"] - report["incumbent_incremental_usd"]) > 0.02:
                    raise RuntimeError("MILP objective mismatch with independently rebuilt dispatch LPs")
                comparison[name][resolution + "_evaluation"] = {k: v for k, v in evaluation.items() if k != "weekly"}
                write_csv(output / f"{name}_weekly_{resolution}.csv", evaluation["weekly"])
            except RuntimeError as exc:
                if "infeasible" not in str(exc).lower():
                    raise
                comparison[name][resolution + "_evaluation"] = {"network_feasible": False, "reason": str(exc)}
            write_json(output / "comparison.json", comparison)
    for resolution in ("representative", "full_hour"):
        key = resolution + "_evaluation"
        if all(key in comparison[name] and comparison[name][key]["network_feasible"] for name in ("network_coupled", "separable")):
            comparison[resolution + "_cost_saving_usd"] = comparison["separable"][key]["incremental_cost_usd"] - comparison["network_coupled"][key]["incremental_cost_usd"]
    comparison["elapsed_seconds_including_validation"] = time.perf_counter() - started
    write_json(output / "comparison.json", comparison)
    result = {"jobs": n, "has_incumbent": True, "status": report["status"], "mip_gap": report["reported_mip_gap"],
              "configuration_preparation_seconds": model.preprocessing_seconds, "milp_solve_seconds": report["solve_seconds"],
              "weekly_configurations": len(model.configurations), "start_binaries": model.nx,
              "representative_incremental_usd": report["incumbent_incremental_usd"],
              "full_hour_cost_saving_usd": comparison.get("full_hour_cost_saving_usd")}
    print(json.dumps(result), flush=True)
    return result


def benchmark_sizes(jobs=(20, 30), processed="data/processed", time_limit=120, full_hours=True, disp=False):
    index = Path("results/larger_case_benchmark.json")
    cases = {c["jobs"]: c for c in json.loads(index.read_text())["cases"]} if index.is_file() else {}
    results = []
    for n in jobs:
        if n not in (10, 20, 30):
            raise ValueError("Supported nested case sizes are 10, 20 and 30")
        results.append(benchmark_case(n, processed, time_limit, full_hours, disp))
        cases[n] = results[-1]
        write_json(index, {"cases": [cases[k] for k in sorted(cases)],
                   "method": "exact_weekly_configuration_MILP_with_SciPy_HiGHS",
                   "milp_time_limit_seconds": time_limit, "allow_shedding": False})
    return results
