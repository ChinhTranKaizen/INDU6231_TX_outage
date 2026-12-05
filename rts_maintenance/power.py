"""Fixed-outage DC dispatch oracle and hour-weighted separable (single-outage) coefficients.

This is an input-validation and screening LP, not the maintenance scheduling MILP.
"""
import json
from pathlib import Path

import numpy as np
from scipy.optimize import linprog
from scipy.sparse import coo_matrix

from .io import digest, read_csv, write_csv, write_json


class Dispatch:
    def __init__(self, processed="data/processed"):
        self.root = Path(processed)
        self.manifest = json.loads((self.root / "manifest.json").read_text())
        for name, expected in self.manifest["files"].items():
            if digest(self.root / name) != expected:
                raise ValueError(f"Modified processed data: {name}")
        self.buses = read_csv(self.root / "buses.csv")
        self.branches = read_csv(self.root / "branches.csv")
        self.generators = read_csv(self.root / "generators.csv")
        self.dc = read_csv(self.root / "dc_links.csv")
        self.reps = read_csv(self.root / "representative_hours.csv")
        with np.load(self.root / "hourly_arrays.npz", allow_pickle=False) as data:
            self.demand = data["demand_mw"]
            self.capacity = data["capacity_mw"]
            self.net_load = data["net_load_mw"]
        self.ng, self.nl, self.nd, self.nn = len(self.generators), len(self.branches), len(self.dc), len(self.buses)
        self.flow_offset = self.ng
        self.dc_offset = self.ng + self.nl
        self.angle_offset = self.dc_offset + self.nd
        self.shed_offset = self.angle_offset + self.nn
        self.nvars = self.shed_offset + self.nn
        self.costs = np.array([float(g["marginal_cost_usd_per_mwh"]) for g in self.generators])
        self.objective = np.r_[self.costs, np.zeros(self.nl + self.nd + self.nn),
                               np.full(self.nn, self.manifest["voll_usd_per_mwh"])]
        self._matrices = {}

    def matrix(self, outages):
        key = frozenset(outages)
        if key in self._matrices:
            return self._matrices[key]
        if not key <= {b["branch_id"] for b in self.branches}:
            raise ValueError("Unknown outage branch")
        rows, cols, values = [], [], []

        def put(row, col, value):
            rows.append(row)
            cols.append(col)
            values.append(value)

        for i, g in enumerate(self.generators):
            put(int(g["bus_index"]), i, 1)
        for i, b in enumerate(self.branches):
            put(int(b["from_index"]), self.flow_offset + i, -1)
            put(int(b["to_index"]), self.flow_offset + i, 1)
        for i, b in enumerate(self.dc):
            put(int(b["from_index"]), self.dc_offset + i, -1)
            put(int(b["to_index"]), self.dc_offset + i, 1)
        for n in range(self.nn):
            put(n, self.shed_offset + n, 1)
        row = self.nn
        for i, b in enumerate(self.branches):
            if b["branch_id"] in key:
                continue
            coefficient = float(b["b_mw_per_rad"])
            put(row, self.flow_offset + i, 1)
            put(row, self.angle_offset + int(b["from_index"]), -coefficient)
            put(row, self.angle_offset + int(b["to_index"]), coefficient)
            row += 1
        # A reference fixes global rotational freedom; fixed-outage island angles may remain free.
        put(row, self.angle_offset, 1)
        matrix = coo_matrix((values, (rows, cols)), shape=(row + 1, self.nvars)).tocsr()
        self._matrices[key] = matrix
        return matrix

    def solve(self, hour, outages=(), allow_shedding=True):
        if not 0 <= hour < len(self.demand):
            raise ValueError("Hour index outside modeled horizon")
        outages = frozenset(outages)
        matrix = self.matrix(outages)
        bounds = self.bounds(hour, outages, allow_shedding)
        rhs = np.r_[self.demand[hour], np.zeros(matrix.shape[0] - self.nn)]
        result = linprog(self.objective, A_eq=matrix, b_eq=rhs, bounds=bounds, method="highs")
        if not result.success:
            raise RuntimeError(f"Dispatch LP failed at hour {hour}: {result.message}")
        return self.summarize(hour, outages, result, matrix, rhs)

    def bounds(self, hour, outages, allow_shedding):
        bounds = [(0, float(v)) for v in self.capacity[hour]]
        bounds += [(0, 0) if b["branch_id"] in outages else (-float(b["rating_mw"]), float(b["rating_mw"])) for b in self.branches]
        bounds += [(-float(b["capacity_mw"]), float(b["capacity_mw"])) for b in self.dc]
        bounds += [(None, None)] * self.nn
        bounds += [(0, float(v) if allow_shedding else 0) for v in self.demand[hour]]
        return bounds

    def summarize(self, hour, outages, result, matrix, rhs):
        residual = float(np.max(np.abs(matrix @ result.x - rhs)))
        if residual > 1e-5:
            raise RuntimeError(f"Dispatch equality residual too large: {residual}")
        flows = result.x[self.flow_offset:self.dc_offset]
        ratings = np.array([float(b["rating_mw"]) for b in self.branches])
        allowed = np.array([0.0 if b["branch_id"] in outages else float(b["rating_mw"]) for b in self.branches])
        violation = float(np.maximum(np.abs(flows) - allowed, 0).max(initial=0))
        outaged_flow = max((abs(float(flows[i])) for i, b in enumerate(self.branches) if b["branch_id"] in outages), default=0.0)
        loading = np.abs(flows) / ratings
        worst = int(loading.argmax())
        dc_flows = result.x[self.dc_offset:self.angle_offset]
        dc_caps = np.array([float(b["capacity_mw"]) for b in self.dc])
        dc_violation = float(np.maximum(np.abs(dc_flows) - dc_caps, 0).max(initial=0))
        if max(violation, dc_violation) > 1e-5:
            raise RuntimeError(f"Dispatch flow-limit violation: AC={violation}, DC={dc_violation}")
        return {"hour_index": int(hour), "objective_usd_per_hour": float(result.fun),
                "generation_cost_usd_per_hour": float(self.costs @ result.x[:self.ng]),
                "shed_mw": float(result.x[self.shed_offset:].sum()), "max_equality_residual": residual,
                "max_ac_flow_limit_violation_mw": violation, "max_dc_flow_limit_violation_mw": dc_violation,
                "max_outaged_branch_flow_mw": outaged_flow,
                "max_ac_loading_ratio": float(loading[worst]),
                "most_loaded_ac_branch": self.branches[worst]["branch_id"],
                "max_dc_loading_ratio": float((np.abs(dc_flows) / dc_caps).max(initial=0))}


def smoke(processed="data/processed", output="data/smoke/dispatch_smoke.json"):
    dispatch = Dispatch(processed)
    selected = sorted({int(dispatch.net_load.argmin()), int(dispatch.net_load.argmax()),
                       int(dispatch.demand.sum(axis=1).argmax()), 0})
    results = [dispatch.solve(h) for h in selected]
    report = {"valid": True, "scope": "fixed_network_dispatch_input_check_not_scheduling_optimization",
              "source_revision": dispatch.manifest["source_revision"], "base_case_hours": results}
    write_json(output, report)
    return report


def screen(instance="data/instances/s42_j10_k2_narrow", processed="data/processed", output="data/screening/core10"):
    dispatch = Dispatch(processed)
    jobs = read_csv(Path(instance) / "jobs.csv")
    info = json.loads((Path(instance) / "instance.json").read_text())
    if info["processed_manifest_sha256"] != digest(Path(processed) / "manifest.json"):
        raise ValueError("Instance belongs to different processed data")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    cache = {}

    def solve(hour, outages=()):
        key = (hour, tuple(sorted(outages)))
        if key not in cache:
            cache[key] = dispatch.solve(hour, outages)
        return cache[key]

    baseline = {t: {"cost": 0.0, "shed": 0.0} for t in range(1, 53)}
    increments = {(j["branch_id"], t): 0.0 for j in jobs for t in range(1, 53)}
    shedding = dict.fromkeys(increments, 0.0)
    for rep in dispatch.reps:
        hour, week, weight = int(rep["hour_index"]), int(rep["week"]), int(rep["weight_hours"])
        base = solve(hour)
        baseline[week]["cost"] += weight * base["objective_usd_per_hour"]
        baseline[week]["shed"] += weight * base["shed_mw"]
        for job in jobs:
            branch = job["branch_id"]
            out = solve(hour, [branch])
            increments[(branch, week)] += weight * (out["objective_usd_per_hour"] - base["objective_usd_per_hour"])
            shedding[(branch, week)] += weight * out["shed_mw"]
    write_csv(output / "baseline_weekly.csv", [{"week": t, "cost_usd": v["cost"], "shed_mwh": v["shed"]} for t, v in baseline.items()])
    write_csv(output / "single_outage_weekly.csv", [{"branch_id": b, "week": t,
              "incremental_cost_usd": v, "total_shed_mwh": shedding[(b, t)]} for (b, t), v in increments.items()])
    start_costs = []
    for j in jobs:
        for start in range(int(j["release_week"]), int(j["deadline_week"]) - int(j["duration_weeks"]) + 2):
            value = sum(increments[(j["branch_id"], t)] for t in range(start, start + int(j["duration_weeks"])))
            start_costs.append({"job_id": j["job_id"], "start_week": start, "incremental_cost_usd": value})
    write_csv(output / "separable_start_costs.csv", start_costs)
    pair_rows = []
    by_id = {j["job_id"]: j for j in jobs}
    for candidate in read_csv(Path(instance) / "interaction_candidates.csv"):
        if int(candidate["can_overlap_under_scheduling_constraints"]) == 0:
            continue
        j, k = by_id[candidate["job_1"]], by_id[candidate["job_2"]]
        for rep in dispatch.reps:
            week, hour = int(rep["week"]), int(rep["hour_index"])
            # Descriptive pair screening restricted to locally possible overlap weeks.
            if not max(int(j["release_week"]), int(k["release_week"])) <= week <= min(int(j["deadline_week"]), int(k["deadline_week"])):
                continue
            base = solve(hour)
            first, second = solve(hour, [j["branch_id"]]), solve(hour, [k["branch_id"]])
            joint = solve(hour, [j["branch_id"], k["branch_id"]])
            interaction = joint["objective_usd_per_hour"] - first["objective_usd_per_hour"] - second["objective_usd_per_hour"] + base["objective_usd_per_hour"]
            pair_rows.append({"branch_1": j["branch_id"], "branch_2": k["branch_id"], "week": week,
                              "hour_index": hour, "interaction_usd_per_hour": interaction,
                              "joint_shed_mw": joint["shed_mw"],
                              "scope": "pair_only_state_not_complete_calendar_cost"})
    write_csv(output / "pair_interactions.csv", pair_rows,
              ["branch_1", "branch_2", "week", "hour_index", "interaction_usd_per_hour", "joint_shed_mw", "scope"])
    report = {"instance_id": info["instance_id"], "dispatch_lp_count": len(cache),
              "processed_manifest_sha256": digest(Path(processed) / "manifest.json"),
              "instance_manifest_sha256": digest(Path(instance) / "instance.json"),
              "weekly_single_outage_rows": len(increments), "start_cost_rows": len(start_costs),
              "max_absolute_pair_interaction_usd_per_hour": max((abs(r["interaction_usd_per_hour"]) for r in pair_rows), default=0),
              "pair_screen_observations": len(pair_rows),
              "nonzero_pair_observations_above_1_dollar_per_hour": sum(abs(r["interaction_usd_per_hour"]) > 1 for r in pair_rows),
              "max_equality_residual": max(r["max_equality_residual"] for r in cache.values()),
              "scope": "representative_hour_screening_not_full_hour_validation_or_schedule_optimization"}
    write_json(output / "screening_report.json", report)
    return report
