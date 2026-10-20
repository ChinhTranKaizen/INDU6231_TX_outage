"""Daily random workloads for an unbiased feasibility study.

These inputs intentionally do not use the legacy weekly feasibility-witness
generator. Long jobs and difficult topologies are retained in the sample.
"""
import itertools
import json
from pathlib import Path

import numpy as np

from .io import digest, read_csv, write_csv, write_json
from .security import DEFAULT_CONTINGENCY_EXCEPTIONS


def geometric_durations(uniforms, mean_days):
    """Inverse CDF couples scenarios while preserving IID geometric marginals."""
    if not np.isfinite(mean_days) or mean_days < 1:
        raise ValueError("Geometric mean must be finite and at least one day")
    uniforms = np.asarray(uniforms, dtype=float)
    if not np.all((uniforms >= 0) & (uniforms < 1)):
        raise ValueError("Uniform draws must lie in [0, 1)")
    if mean_days == 1:
        return np.ones(uniforms.shape, dtype=np.int64)
    return (np.floor(np.log1p(-uniforms) / np.log1p(-1 / mean_days)) + 1).astype(np.int64)


def sample_jobs(branches, n_jobs, mean_days, seasonal_percent, seed,
                horizon_days=364, window_days=90):
    if not 1 <= n_jobs <= min(20, len(branches)):
        raise ValueError("Number of jobs must be from 1 to 20, within branch count")
    if not 0 <= seasonal_percent <= 100:
        raise ValueError("Seasonal percentage must lie in [0, 100]")
    if not 1 <= window_days <= horizon_days:
        raise ValueError("Seasonal window must fit within the planning horizon")
    if len({b["branch_id"] for b in branches}) != len(branches):
        raise ValueError("Branch IDs must be unique")
    # Independent streams ensure that changing one factor does not alter the
    # other draws. Prefixes and common uniforms support paired comparisons.
    streams = [np.random.default_rng(s) for s in np.random.SeedSequence(seed).spawn(4)]
    roster = streams[0].permutation(len(branches))[:min(20, len(branches))]
    durations = geometric_durations(streams[1].random(len(roster)), mean_days)
    seasonal_draws = streams[2].random(len(roster))
    windows = streams[3].integers(1, horizon_days - window_days + 2, size=len(roster))
    jobs = []
    for j in range(n_jobs):
        branch = branches[roster[j]]
        seasonal = bool(seasonal_draws[j] < seasonal_percent / 100)
        release = int(windows[j]) if seasonal else 1
        deadline = release + window_days - 1 if seasonal else horizon_days
        duration = int(durations[j])
        jobs.append({"job_id": f"J{j + 1:03}", "branch_id": branch["branch_id"],
            "duration_days": duration, "seasonal": int(seasonal),
            "release_day": release, "deadline_day": deadline,
            "crew_area": int(branch["from_area"]), "crew_demand": 1,
            "mandatory": 1, "duration_fits_window": int(duration <= deadline - release + 1)})
    return jobs


def generate_daily(instance, n_jobs=10, mean_days=9, seasonal_percent=30, seed=42,
                   processed="data/processed", horizon_days=364, window_days=90, crews=2):
    root, output = Path(processed), Path(instance)
    manifest = json.loads((root / "manifest.json").read_text())
    if horizon_days * 24 > manifest["modeled_hours"]:
        raise ValueError("Horizon exceeds the available hourly network profiles")
    if crews < 1:
        raise ValueError("At least one crew per area is required")
    if digest(root / "branches.csv") != manifest["files"]["branches.csv"]:
        raise ValueError("Modified processed branch data")
    jobs = sample_jobs(read_csv(root / "branches.csv"), n_jobs, mean_days,
                       seasonal_percent, seed, horizon_days, window_days)
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / "jobs.csv", jobs)
    write_csv(output / "crews.csv", [{"area": a, "day": d, "available_crews": crews}
        for a in (1, 2, 3) for d in range(1, horizon_days + 1)])
    report = {"schema_version": "daily_geometric_v1", "seed": seed, "n_jobs": n_jobs,
        "mean_duration_days": mean_days, "geometric_p": 1 / mean_days,
        "population_sd_days": float(np.sqrt(mean_days * (mean_days - 1))),
        "seasonal_probability": seasonal_percent / 100,
        "realized_seasonal_jobs": sum(j["seasonal"] for j in jobs),
        "seasonal_window_days": window_days, "horizon_days": horizon_days,
        "branch_sampling": "uniform_without_replacement_all_120_AC_branches",
        "window_placement": "uniform_integer_start_within_horizon",
        "crew_area_assignment": "branch_from_area", "synthetic_pair_conflicts": False,
        "all_jobs_mandatory": True, "durations_known_at_scheduling": True,
        "contingency_exceptions": list(DEFAULT_CONTINGENCY_EXCEPTIONS),
        "intrinsically_infeasible_jobs": [j["job_id"] for j in jobs if not j["duration_fits_window"]],
        "feasibility_conditioning_or_duration_clipping": False,
        "network_feasibility": "not_solved", "source_revision": manifest["source_revision"],
        "processed_manifest_sha256": digest(root / "manifest.json"),
        "compatible_solver": "daily_network_MILP_required_legacy_weekly_solver_not_applicable",
        "files": {name: digest(output / name) for name in ("jobs.csv", "crews.csv")}}
    write_json(output / "instance.json", report)
    return report


def experiment_grid(config="configs/feasibility_study.json", output="data/experiments/grid.csv"):
    settings = json.loads(Path(config).read_text())
    rows = [{"n_jobs": n, "mean_duration_days": m, "geometric_p": 1 / m,
             "population_sd_days": float(np.sqrt(m * (m - 1))), "seasonal_percent": x,
             "seasonal_window_days": settings["seasonal_window_days"],
             "horizon_days": settings["horizon_days"]}
            for n, m, x in itertools.product(settings["job_counts"], settings["mean_duration_days"],
                                             settings["seasonal_percentages"])]
    write_csv(output, rows)
    return {"parameter_cells": len(rows), "output": str(output),
            "repetitions_per_cell": settings["repetitions_per_cell"], "simulation_executed": False}
