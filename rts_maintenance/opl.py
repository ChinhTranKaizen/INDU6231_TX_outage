"""Export one screened case as OPL .dat parameters, with one-based indices."""
import json
from pathlib import Path

from .io import digest, read_csv
from .power import Dispatch
from .synthesize import validate_instance


def export_opl(instance="data/instances/s42_j10_k2_narrow", processed="data/processed",
               screening="data/screening/core10", output="data/opl/core10.dat"):
    instance, screening = Path(instance), Path(screening)
    validate_instance(instance, processed)
    report = json.loads((screening / "screening_report.json").read_text())
    if report["instance_manifest_sha256"] != digest(instance / "instance.json"):
        raise ValueError("Screening coefficients belong to a different instance")
    d = Dispatch(processed)
    jobs = read_csv(instance / "jobs.csv")
    costs = {(r["job_id"], int(r["start_week"])): float(r["incremental_cost_usd"])
             for r in read_csv(screening / "separable_start_costs.csv")}
    branch_index = {b["branch_id"]: i + 1 for i, b in enumerate(d.branches)}
    job_index = {j["job_id"]: i + 1 for i, j in enumerate(jobs)}
    branch_job = {j["branch_id"]: i + 1 for i, j in enumerate(jobs)}
    big_m = {r["branch_id"]: float(r["big_m_mw"]) for r in read_csv(instance / "branch_big_m.csv")}
    conflicts = read_csv(instance / "conflicts.csv")
    hours = [int(r["hour_index"]) for r in d.reps]
    crew_map = {(int(r["area"]), int(r["week"])): int(r["available_crews"])
                for r in read_csv(instance / "crews.csv")}
    allowed, start_cost = [], []
    for j in jobs:
        row = [int(int(j["release_week"]) <= t <= int(j["deadline_week"]) - int(j["duration_weeks"]) + 1)
               for t in range(1, 53)]
        for t, valid in enumerate(row, 1):
            if valid and (j["job_id"], t) not in costs:
                raise ValueError("Missing cost for an eligible start")
        allowed.append(row)
        start_cost.append([costs.get((j["job_id"], t), 0) for t in range(1, 53)])
    values = {
        "nJobs": len(jobs), "nWeeks": 52, "nAreas": 3, "nHours": len(hours),
        "nBuses": d.nn, "nBranches": d.nl, "nGenerators": d.ng, "nDC": d.nd,
        "nConflicts": len(conflicts), "voll": d.manifest["voll_usd_per_mwh"],
        "jobBranch": [branch_index[j["branch_id"]] for j in jobs],
        "jobArea": [int(j["crew_area"]) for j in jobs],
        "duration": [int(j["duration_weeks"]) for j in jobs],
        "release": [int(j["release_week"]) for j in jobs],
        "deadline": [int(j["deadline_week"]) for j in jobs],
        "allowedStart": allowed, "startCost": start_cost,
        "crewCapacity": [[crew_map[(a, t)] for t in range(1, 53)] for a in (1, 2, 3)],
        "conflictJob1": [job_index[c["job_1"]] for c in conflicts],
        "conflictJob2": [job_index[c["job_2"]] for c in conflicts],
        "branchFrom": [int(b["from_index"]) + 1 for b in d.branches],
        "branchTo": [int(b["to_index"]) + 1 for b in d.branches],
        "branchB": [float(b["b_mw_per_rad"]) for b in d.branches],
        "branchRating": [float(b["rating_mw"]) for b in d.branches],
        "branchJob": [branch_job.get(b["branch_id"], 0) for b in d.branches],
        "branchBigM": [big_m.get(b["branch_id"], 0) for b in d.branches],
        "generatorBus": [int(g["bus_index"]) + 1 for g in d.generators],
        "generatorCost": d.costs.tolist(),
        "dcFrom": [int(b["from_index"]) + 1 for b in d.dc],
        "dcTo": [int(b["to_index"]) + 1 for b in d.dc],
        "dcCapacity": [float(b["capacity_mw"]) for b in d.dc],
        "hourWeek": [int(r["week"]) for r in d.reps],
        "hourWeight": [int(r["weight_hours"]) for r in d.reps],
        "demand": d.demand[hours].T.tolist(),
        "generatorCapacity": d.capacity[hours].T.tolist(),
    }
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "// Generated data only; no scheduling model or optimality claim.\n"
    text += "// All array indices are one-based. branchJob=0 means permanently available.\n"
    text += "// Fix start binaries to zero wherever allowedStart[j][t]=0.\n"
    text += "\n".join(f"{name} = {json.dumps(value, separators=(',', ':'), allow_nan=False)};" for name, value in values.items()) + "\n"
    path.write_text(text)
    return {"output": str(path), "jobs": len(jobs), "representative_hours": len(hours),
            "opl_compiler_validation": "not_run_cplex_not_installed"}
