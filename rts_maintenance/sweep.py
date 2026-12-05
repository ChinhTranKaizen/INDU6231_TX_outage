"""Run the daily feasibility sweep over the configured workload grid.

When the schedule-independent capacity cut proves every calendar infeasible,
the runner uses it and solves no scheduling MILP. Otherwise it classifies each
workload with the exact daily Benders classifier in daily.py, in parallel.
"""
import hashlib
import itertools
import json
import time
from pathlib import Path

import numpy as np
from scipy.optimize import linprog
from scipy.stats import beta

from .experiments import sample_jobs
from .io import digest, read_csv, write_csv, write_json
from .security import SecurityDispatch, exception_reasons


def capacity_cut_certificate(dispatch, bus_ids=("207", "208"), horizon_days=364):
    """Upper bound secure imports for EVERY possible maintenance calendar.

    For each boundary maintenance pattern, include its base state and every
    allowed additional boundary-branch failure. The worst of those states must
    balance. Maximizing its capacity over all patterns gives an optimistic,
    calendar-independent bound. Internal outages cannot increase this bound.
    """
    lookup = {b["bus_id"]: int(b["bus_index"]) for b in dispatch.buses}
    if not set(bus_ids) <= set(lookup):
        raise ValueError("Capacity-cut buses not found")
    nodes = {lookup[b] for b in bus_ids}
    post = {b["branch_id"]: float(b["rating_mw"]) for b in dispatch.branches}
    post.update(zip(getattr(dispatch, "ids", ()), (float(r) for r in getattr(dispatch, "ratings", ()))))
    if not 1 <= horizon_days * 24 <= len(dispatch.demand):
        raise ValueError("Cut horizon exceeds the hourly profiles")
    boundary = [b for b in dispatch.branches if
        (int(b["from_index"]) in nodes) != (int(b["to_index"]) in nodes)]
    if len(boundary) > 12:
        raise ValueError("Boundary-pattern certificate is limited to 12 branches")
    hvdc = sum(float(b["capacity_mw"]) for b in dispatch.dc if
        (int(b["from_index"]) in nodes) != (int(b["to_index"]) in nodes))
    patterns = []
    for bits in itertools.product((0, 1), repeat=len(boundary)):
        maintained = [b["branch_id"] for b, bit in zip(boundary, bits) if bit]
        available = [b for b, bit in zip(boundary, bits) if not bit]
        scenarios = [None] + [b["branch_id"] for b in available
                              if b["branch_id"] not in dispatch.contingency_exceptions]
        # Intact case: continuous ratings. After a further failure: the post-contingency rating.
        capacities = [(sum((float(b["rating_mw"]) if failed is None else post[b["branch_id"]]) for b in available
                           if b["branch_id"] != failed) + hvdc, failed) for failed in scenarios]
        limit, failed = min(capacities, key=lambda x: x[0])
        patterns.append({"maintained_boundary_branches": maintained,
            "limiting_additional_contingency": failed, "worst_case_import_capacity_mw": limit})
    secure_import_bound = max(p["worst_case_import_capacity_mw"] for p in patterns)
    count = horizon_days * 24
    demand = dispatch.demand[:count, sorted(nodes)].sum(axis=1)
    generators = [g for g, record in enumerate(dispatch.generators) if int(record["bus_index"]) in nodes]
    capacity = dispatch.capacity[:count, generators].sum(axis=1)
    deficit = demand - capacity - secure_import_bound
    failed_hours = np.flatnonzero(deficit > 1e-6)
    witness = int(deficit.argmax())
    # This tiny relaxed supply LP is infeasible only when even the optimistic
    # aggregate resources cannot balance. It is not a full network MILP solve.
    relaxation = linprog(np.zeros(2), A_eq=[[1, 1]], b_eq=[float(demand[witness])],
        bounds=[(0, float(capacity[witness])), (0, float(secure_import_bound))], method="highs")
    proven = bool(len(failed_hours))
    if proven and relaxation.status != 2:
        raise RuntimeError("Supply-cut proof disagrees with its independent LP")
    return {"proves_all_maintenance_calendars_infeasible": proven,
        "bus_subset": list(bus_ids), "horizon_days": horizon_days,
        "contingency_exceptions": sorted(dispatch.contingency_exceptions),
        "contingency_exception_reasons": exception_reasons(dispatch.contingency_exceptions),
        "boundary_branches": [{"branch_id": b["branch_id"], "rating_mw": float(b["rating_mw"])} for b in boundary],
        "maximum_hvdc_import_mw": hvdc, "boundary_maintenance_patterns": patterns,
        "maximum_secure_import_capacity_over_all_patterns_mw": secure_import_bound,
        "witness_hour_index": witness, "witness_day": witness // 24 + 1,
        "witness_demand_mw": float(demand[witness]),
        "witness_available_local_generation_mw": float(capacity[witness]),
        "witness_shortfall_mw": float(deficit[witness]),
        "relaxed_supply_lp_status": int(relaxation.status),
        "infeasible_hour_indices": failed_hours.tolist(),
        "scope": "necessary_full_hour_security_condition_independent_of_job_draws"}


def run_sweep(config="configs/feasibility_study.json", processed="data/processed",
              output="results/feasibility_sweep", repetitions=100, seed_start=10000,
              pilot=False, plots=False, workers=None, time_limit=600):
    if repetitions < 1 or seed_start < 0:
        raise ValueError("Positive repetitions and nonnegative starting seed are required")
    started = time.perf_counter()
    settings = json.loads(Path(config).read_text())
    if not settings["all_jobs_mandatory"] or settings["duration_distribution"] != "geometric_positive_integers":
        raise ValueError("Unsupported study definition")
    if settings["branch_sampling"] != "uniform_without_replacement_from_all_AC_branches":
        raise ValueError("Unsupported branch sampling rule")
    if settings["truncate_or_resample_durations"] or settings["synthetic_pair_conflicts"]:
        raise ValueError("This sweep requires unconditioned durations and no synthetic conflicts")
    d = SecurityDispatch(processed, contingency_exceptions=settings["contingency_exceptions"],
                         post_contingency_rating=settings.get("post_contingency_rating", "continuous"))
    certificate = capacity_cut_certificate(d, horizon_days=settings["horizon_days"])
    certified = certificate["proves_all_maintenance_calendars_infeasible"]
    if certified:
        # Independently confirm actual fixed-outage network infeasibility for the
        # witness, not just the aggregate cut relaxation.
        try:
            d.solve(certificate["witness_hour_index"])
        except RuntimeError as exc:
            if "infeasible" not in str(exc).lower():
                raise
            certificate["independent_preventive_dispatch_infeasible"] = True
        else:
            raise RuntimeError("Network dispatch contradicts the universal cut certificate")
    path = Path(output)
    path.mkdir(parents=True, exist_ok=True)
    write_json(path / "security_certificate.json", certificate)
    cells = list(itertools.product(settings["job_counts"], settings["mean_duration_days"], settings["seasonal_percentages"]))
    if pilot:
        cells = [(1, 1, 15), (10, 15, 30), (20, 30, 45)]
    seeds = range(seed_start, seed_start + repetitions)
    classified, singles = {}, None
    if not certified:
        from .daily import classify_sweep
        classified, singles = classify_sweep(settings, processed, path, cells, seeds, workers, time_limit)
    branches, rows = d.branches, []
    for number, (n, mean, x) in enumerate(cells, 1):
        oversized, seasonal_total, duration_sum, duration_max, job_count = 0, 0, 0, 0, 0
        hashes = hashlib.sha256()
        window_mask = []
        for repeat in range(repetitions):
            jobs = sample_jobs(branches, n, mean, x, seed_start + repeat,
                settings["horizon_days"], settings["seasonal_window_days"])
            hashes.update(json.dumps(jobs, sort_keys=True, separators=(",", ":")).encode() + b"\n")
            window_failure = any(not j["duration_fits_window"] for j in jobs)
            window_mask.append("1" if window_failure else "0")
            oversized += int(window_failure)
            seasonal_total += sum(j["seasonal"] for j in jobs)
            duration_sum += sum(j["duration_days"] for j in jobs)
            duration_max = max(duration_max, max(j["duration_days"] for j in jobs))
            job_count += n
        tail = 1 - 1 / mean
        per_job_fit = ((1 - x / 100) * (1 - tail ** settings["horizon_days"])
                       + (x / 100) * (1 - tail ** settings["seasonal_window_days"]))
        status = [classified[(n, mean, x, s)]["status"] if classified else "infeasible" for s in seeds]
        feasible, unresolved = status.count("feasible"), status.count("unresolved")
        # Clopper-Pearson 95%; unresolved workloads count as infeasible for the
        # lower bound and as feasible for the upper bound.
        low = float(beta.ppf(0.025, feasible, repetitions - feasible + 1)) if feasible else 0.0
        high_k = feasible + unresolved
        high = float(beta.ppf(0.975, high_k + 1, repetitions - high_k)) if high_k < repetitions else 1.0
        rows.append({"n_jobs": n, "mean_duration_days": mean, "seasonal_percent": x,
            "repetitions": repetitions, "feasible": feasible, "infeasible": status.count("infeasible"),
            "unresolved": unresolved, "feasibility_rate": feasible / repetitions,
            "feasibility_lower_bound": low, "feasibility_upper_bound": high,
            "network_cut_certified_infeasible": repetitions if certified else 0,
            "window_infeasible": oversized, "window_infeasibility_rate": oversized / repetitions,
            "theoretical_window_infeasibility_rate": 1 - per_job_fit ** n,
            "sample_mean_duration_days": duration_sum / job_count,
            "sample_max_duration_days": duration_max, "realized_seasonal_fraction": seasonal_total / job_count,
            "window_failure_mask_by_repetition": "".join(window_mask),
            "sampled_jobs_stream_sha256": hashes.hexdigest()})
        if number % 60 == 0 or number == len(cells):
            print(f"Sweep: {number}/{len(cells)} cells, {number * repetitions:,} sampled workloads", flush=True)
    write_csv(path / "cells.csv", rows)
    elapsed = time.perf_counter() - started
    report = {"study": "full_hour_annual_preventive_security_feasibility", "pilot": pilot,
        "parameter_cells": len(cells), "repetitions_per_cell": repetitions,
        "sampled_workloads": len(cells) * repetitions,
        "sampled_jobs": sum(r["n_jobs"] * repetitions for r in rows),
        "feasible": sum(r["feasible"] for r in rows), "infeasible": sum(r["infeasible"] for r in rows),
        "unresolved": sum(r["unresolved"] for r in rows),
        "window_infeasible_workloads": sum(r["window_infeasible"] for r in rows),
        "network_cut_certified_workloads": len(cells) * repetitions if certified else 0,
        "classification_counts_overlap": True, "elapsed_seconds": elapsed,
        "timing_scope": "classification_and_sampling_excludes_plotting",
        "base_seed": seed_start, "repetition_seeds": list(range(seed_start, seed_start + repetitions)),
        "common_random_numbers_across_cells": True,
        "classification_method": ("exact_necessary_capacity_cut_for_every_possible_maintenance_calendar" if certified
                                  else "daily_logic_benders_start_day_milp_with_full_hour_preventive_n1_checks"),
        "infeasible_reasons": {k: sum(1 for r in classified.values() if r["status"] == "infeasible" and r["reason"] == k)
                               for k in sorted({r["reason"] for r in classified.values() if r["status"] == "infeasible"})},
        "full_network_scheduling_milp_solves": 0,
        "master_milp_solves": sum(r.get("iterations", 0) for r in classified.values()),
        "classifier_security_lp_solves": sum(r.get("lp_solves", 0) for r in classified.values()),
        "single_outage_table_lp_checks": singles["lp_checks"] if singles else 0,
        "single_outages_with_infeasible_hours": {k or "intact": len(v) for k, v in singles["infeasible_hours"].items() if v} if singles else {},
        "independent_security_dispatch_lp_solves": d.lp_solves,
        "confidence_interval_note": "Per-cell Clopper-Pearson 95% bounds; unresolved workloads widen the interval",
        "study_definition": settings, "source_revision": d.manifest["source_revision"],
        "processed_manifest_sha256": digest(Path(processed) / "manifest.json"),
        "config_sha256_at_run": digest(config), "cells_csv_sha256": digest(path / "cells.csv")}
    write_json(path / "summary.json", report)
    if plots:
        plot_sweep(path)
    return report


def plot_sweep(output="results/feasibility_sweep"):
    """Standalone scientific figures; plotting is optional for solver-only installs."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    path = Path(output)
    rows = read_csv(path / "cells.csv")
    summary = json.loads((path / "summary.json").read_text())
    settings = summary["study_definition"]
    n_values = sorted({int(r["n_jobs"]) for r in rows})
    means = sorted({int(r["mean_duration_days"]) for r in rows})
    fractions = sorted({int(r["seasonal_percent"]) for r in rows})
    for metric, name, title, cmap in [
            ("feasibility_rate", "feasibility_heatmaps", "Full-hour N−1 feasibility rate", "Blues"),
            ("window_infeasibility_rate", "window_infeasibility_heatmaps", "Duration exceeds a job's window: a separate infeasibility diagnostic", "YlOrRd")]:
        fig, axes = plt.subplots(1, len(fractions), figsize=(14.5, 8), layout="constrained", sharey=True)
        axes = np.atleast_1d(axes)
        for ax, fraction in zip(axes, fractions):
            grid = np.full((len(n_values), len(means)), np.nan)
            for r in rows:
                if int(r["seasonal_percent"]) == fraction:
                    grid[n_values.index(int(r["n_jobs"])), means.index(int(r["mean_duration_days"]))] = 100 * float(r[metric])
            image = ax.imshow(grid, origin="lower", vmin=0, vmax=100, aspect="auto", cmap=cmap)
            ax.set_title(f"Seasonal probability: {fraction}%", fontsize=12, pad=12)
            ax.set_xticks(range(len(means)), means)
            ax.set_yticks(range(len(n_values)), n_values)
            ax.set_xlabel("Mean duration (days)", labelpad=9)
            ax.set_xticks(np.arange(len(means) + 1) - 0.5, minor=True)
            ax.set_yticks(np.arange(len(n_values) + 1) - 0.5, minor=True)
            ax.grid(which="minor", color="#d7dde4", linewidth=0.45)
            ax.tick_params(which="minor", bottom=False, left=False)
            for (i, j), value in np.ndenumerate(grid):
                if np.isfinite(value):
                    ax.text(j, i, f"{value:.0f}", ha="center", va="center", fontsize=7,
                            color="white" if value > 65 else "#273445")
        axes[0].set_ylabel("Number of mandatory jobs", labelpad=10)
        fig.colorbar(image, ax=axes, label="Percent", shrink=0.83, pad=0.025)
        fig.suptitle(title, fontsize=15, fontweight="bold")
        fig.supxlabel(f"{summary['repetitions_per_cell']} workloads/cell · {settings['seasonal_window_days']}-day seasonal windows · "
                      f"{settings['horizon_days']}-day horizon · only {'/'.join(settings['contingency_exceptions'])} excluded", fontsize=10)
        fig.savefig(path / f"{name}.png", dpi=160, facecolor="white")
        plt.close(fig)
