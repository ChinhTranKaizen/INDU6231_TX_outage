"""Time-indexed maintenance MILPs built for scipy.optimize.milp / HiGHS.

All jobs are mandatory. The default network model prohibits load shedding.
"""
import heapq
import json
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import scipy
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .io import digest, read_csv, write_csv, write_json
from .power import Dispatch
from .synthesize import check_schedule, validate_instance


class Rows:
    """Assemble sparse ranged/equality constraints without dense intermediate matrices."""
    def __init__(self):
        self.i, self.j, self.v, self.lower, self.upper = [], [], [], [], []

    def add(self, entries, lower=-np.inf, upper=np.inf):
        row = len(self.lower)
        for col, value in entries:
            if value:
                self.i.append(row)
                self.j.append(col)
                self.v.append(float(value))
        self.lower.append(lower)
        self.upper.append(upper)

    def constraint(self, nvars):
        matrix = coo_matrix((self.v, (self.i, self.j)), shape=(len(self.lower), nvars)).tocsc()
        return LinearConstraint(matrix, np.array(self.lower), np.array(self.upper))


def angle_bounds(branches, job_branches, nn):
    adjacency = defaultdict(list)
    for b in branches:
        if b["branch_id"] not in job_branches:
            a, z = int(b["from_index"]), int(b["to_index"])
            bound = float(b["rating_mw"]) / float(b["b_mw_per_rad"])
            adjacency[a].append((z, bound))
            adjacency[z].append((a, bound))
    distances, queue = {0: 0.0}, [(0.0, 0)]
    while queue:
        distance, node = heapq.heappop(queue)
        if distance > distances[node]:
            continue
        for neighbor, weight in adjacency[node]:
            if distance + weight < distances.get(neighbor, np.inf):
                distances[neighbor] = distance + weight
                heapq.heappush(queue, (distance + weight, neighbor))
    if len(distances) != nn:
        raise ValueError("A connected permanently available AC subnetwork is required")
    return np.array([distances[n] * (1 + 1e-9) for n in range(nn)])


class ScheduleModel:
    def __init__(self, instance="data/instances/s42_j10_k2_narrow", processed="data/processed",
                 screening="data/screening/core10", network=True, allow_shedding=False,
                 n_minus_one=False, strict_contingencies=False, contingency_exceptions=None,
                 full_hour_pricing=False):
        if n_minus_one and (network or allow_shedding):
            raise ValueError("N-1 requires the configuration formulation and zero shedding")
        validate_instance(instance, processed)
        self.instance, self.processed = Path(instance), Path(processed)
        self.n_minus_one = n_minus_one
        if n_minus_one:
            from .security import SecurityDispatch, resolve_exceptions
            exceptions = resolve_exceptions(strict_contingencies, contingency_exceptions)
            self.d = (SecurityDispatch(processed) if exceptions is None
                      else SecurityDispatch(processed, contingency_exceptions=exceptions))
        else:
            self.d = Dispatch(processed)
        self.full_hour_pricing = full_hour_pricing
        if full_hour_pricing:
            # Every hour of the year stands for itself: the objective is then the
            # exact full-year increment instead of a three-hour-per-week estimate.
            self.d.reps = [{"hour_index": h, "week": h // 168 + 1, "weight_hours": 1}
                           for h in range(len(self.d.demand))]
        self.jobs = read_csv(self.instance / "jobs.csv")
        for job in self.jobs:
            for key in ("duration_weeks", "crew_area", "crew_demand", "release_week", "deadline_week"):
                job[key] = int(job[key])
        self.job_lookup = {j["job_id"]: i for i, j in enumerate(self.jobs)}
        self.branch_job = {j["branch_id"]: i for i, j in enumerate(self.jobs)}
        self.crews = {(int(r["area"]), int(r["week"])): int(r["available_crews"])
                      for r in read_csv(self.instance / "crews.csv")}
        self.conflicts = read_csv(self.instance / "conflicts.csv")
        self.weeks = sorted({t for j in self.jobs for t in range(j["release_week"], j["deadline_week"] + 1)})
        self.week_position = {t: i for i, t in enumerate(self.weeks)}
        self.starts = [(i, t) for i, j in enumerate(self.jobs)
                       for t in range(j["release_week"], j["deadline_week"] - j["duration_weeks"] + 2)]
        self.nx = len(self.starts)
        self.ny = len(self.jobs) * len(self.weeks)
        self.active_starts = {(i, t): [k for k, (j, s) in enumerate(self.starts)
                                      if j == i and s <= t < s + self.jobs[i]["duration_weeks"]]
                              for i in range(len(self.jobs)) for t in self.weeks}
        self.reps = [r for r in self.d.reps if int(r["week"]) in self.week_position]
        self.network, self.allow_shedding = network, allow_shedding
        self.model_label = "network_coupled_direct" if network else "separable"
        self.scale = 1000.0  # Optimize thousands of USD, including a fixed baseline offset.
        self.oracle_cache = {}
        self.baseline_cache = {}
        self.baseline_active = sum(int(r["weight_hours"]) * self.baseline_dispatch(int(r["hour_index"]))["objective_usd_per_hour"] for r in self.reps)
        self.nvars = self.nx + self.ny + (len(self.reps) * self.d.nvars + 1 if network else 0)
        self.objective = np.zeros(self.nvars)
        self.integrality = np.zeros(self.nvars, dtype=np.int32)
        self.integrality[:self.nx] = 1
        self.lower, self.upper = np.zeros(self.nvars), np.ones(self.nvars)
        self.rows = Rows()
        self.build_calendar()
        if network:
            self.build_network()
        else:
            self.build_separable(screening)
        self.constraint = self.rows.constraint(self.nvars)

    def dispatch(self, hour, outages=()):
        key = (int(hour), tuple(sorted(outages)))
        if key not in self.oracle_cache:
            self.oracle_cache[key] = self.d.solve(int(hour), outages, allow_shedding=self.allow_shedding)
        return self.oracle_cache[key]

    def baseline_dispatch(self, hour):
        # A fixed ordinary intact-network baseline remains defined even if the
        # intact grid cannot satisfy N-1. It changes no decisions or constraints.
        if not self.n_minus_one:
            return self.dispatch(hour)
        if hour not in self.baseline_cache:
            self.baseline_cache[hour] = Dispatch.solve(self.d, hour, allow_shedding=False)
        return self.baseline_cache[hour]

    def y(self, job, week):
        return self.nx + job * len(self.weeks) + self.week_position[week]

    def build_calendar(self):
        for i, job in enumerate(self.jobs):
            self.rows.add([(k, 1) for k, (j, _) in enumerate(self.starts) if j == i], 1, 1)
            for t in self.weeks:
                self.rows.add([(self.y(i, t), 1)] + [(k, -1) for k in self.active_starts[(i, t)]], 0, 0)
                if not self.active_starts[(i, t)]:
                    self.upper[self.y(i, t)] = 0
        for t in self.weeks:
            for area in (1, 2, 3):
                self.rows.add([(self.y(i, t), j["crew_demand"]) for i, j in enumerate(self.jobs) if j["crew_area"] == area],
                              upper=self.crews[(area, t)])
            for pair in self.conflicts:
                self.rows.add([(self.y(self.job_lookup[pair["job_1"]], t), 1),
                               (self.y(self.job_lookup[pair["job_2"]], t), 1)], upper=1)

    def build_separable(self, screening):
        screening = Path(screening)
        report = json.loads((screening / "screening_report.json").read_text())
        if report["instance_manifest_sha256"] != digest(self.instance / "instance.json"):
            raise ValueError("Screening inputs do not match this maintenance instance")
        # Existing screened costs allow shedding. Reuse under hard service only when all
        # representative single-outage LPs had zero shed, which certifies equal optima.
        if not self.allow_shedding:
            if any(float(r["total_shed_mwh"]) > 1e-6 for r in read_csv(screening / "single_outage_weekly.csv")):
                raise ValueError("Hard-service separable costs require rescreening single outages")
        costs = {(r["job_id"], int(r["start_week"])): float(r["incremental_cost_usd"])
                 for r in read_csv(screening / "separable_start_costs.csv")}
        for k, (i, t) in enumerate(self.starts):
            self.objective[k] = costs[(self.jobs[i]["job_id"], t)] / self.scale

    def build_network(self):
        d = self.d
        big_m = {r["branch_id"]: float(r["big_m_mw"]) for r in read_csv(self.instance / "branch_big_m.csv")}
        angles = angle_bounds(d.branches, self.branch_job, d.nn)
        # Reuse KCL and ordinary line equations from the independent fixed-outage LP.
        # Scheduled-line equations are replaced below by four conditional inequalities.
        common = d.matrix(self.branch_job).tocoo()
        for h, rep in enumerate(self.reps):
            hour, week, weight = int(rep["hour_index"]), int(rep["week"]), int(rep["weight_hours"])
            offset = self.nx + self.ny + h * d.nvars
            self.objective[offset:offset + d.nvars] = weight * d.objective / self.scale
            self.lower[offset:offset + d.nvars] = 0
            self.upper[offset:offset + d.ng] = d.capacity[hour]
            for ell, branch in enumerate(d.branches):
                idx = offset + d.flow_offset + ell
                rating = float(branch["rating_mw"])
                self.lower[idx], self.upper[idx] = -rating, rating
            for ell, link in enumerate(d.dc):
                idx = offset + d.dc_offset + ell
                cap = float(link["capacity_mw"])
                self.lower[idx], self.upper[idx] = -cap, cap
            self.lower[offset + d.angle_offset:offset + d.shed_offset] = -angles
            self.upper[offset + d.angle_offset:offset + d.shed_offset] = angles
            self.upper[offset + d.shed_offset:offset + d.nvars] = d.demand[hour] if self.allow_shedding else 0
            # Batch append a shifted sparse block, avoiding a Python loop over every entry.
            row_offset = len(self.rows.lower)
            self.rows.i.extend((common.row + row_offset).tolist())
            self.rows.j.extend((common.col + offset).tolist())
            self.rows.v.extend(common.data.tolist())
            rhs = np.r_[d.demand[hour], np.zeros(common.shape[0] - d.nn)]
            self.rows.lower.extend(rhs.tolist())
            self.rows.upper.extend(rhs.tolist())
            for ell, branch in enumerate(d.branches):
                name = branch["branch_id"]
                if name not in self.branch_job:
                    continue
                y = self.y(self.branch_job[name], week)
                flow = offset + d.flow_offset + ell
                theta_o = offset + d.angle_offset + int(branch["from_index"])
                theta_r = offset + d.angle_offset + int(branch["to_index"])
                b, rating, m = float(branch["b_mw_per_rad"]), float(branch["rating_mw"]), big_m[name]
                self.rows.add([(flow, 1), (theta_o, -b), (theta_r, b), (y, -m)], upper=0)
                self.rows.add([(flow, -1), (theta_o, b), (theta_r, -b), (y, -m)], upper=0)
                self.rows.add([(flow, 1), (y, rating)], upper=rating)
                self.rows.add([(flow, -1), (y, rating)], upper=rating)
        # Remove the constant intact-network active-week cost. Keeping the offset in
        # the objective makes the relative MIP gap measure incremental maintenance cost.
        self.lower[-1], self.upper[-1] = 1, 1
        self.objective[-1] = -self.baseline_active / self.scale

    def solve(self, time_limit=120, relative_gap=1e-6, disp=False, fixed_starts=None):
        lower, upper = self.lower.copy(), self.upper.copy()
        if fixed_starts is not None:
            for k, (j, t) in enumerate(self.starts):
                lower[k] = upper[k] = int(fixed_starts[self.jobs[j]["job_id"]] == t)
        started = time.perf_counter()
        result = milp(self.objective, integrality=self.integrality, bounds=Bounds(lower, upper),
                      constraints=self.constraint,
                      options={"time_limit": float(time_limit), "mip_rel_gap": float(relative_gap), "disp": disp})
        elapsed = time.perf_counter() - started
        bound = getattr(result, "mip_dual_bound", None)
        gap = getattr(result, "mip_gap", None)
        report = {"model": self.model_label,
                  "status": int(result.status), "message": result.message,
                  "success": bool(result.success), "has_incumbent": result.x is not None,
                  "solve_seconds": elapsed, "time_limit_seconds": float(time_limit),
                  "requested_relative_gap": relative_gap, "reported_mip_gap": None if gap is None else float(gap),
                  "lower_bound_incremental_usd": None if bound is None else float(bound * self.scale),
                  "incumbent_incremental_usd": None if result.fun is None else float(result.fun * self.scale),
                  "mip_nodes": int(getattr(result, "mip_node_count", 0) or 0),
                  "start_binaries": self.nx, "activity_variables": self.ny,
                  "continuous_variables": self.nvars - self.nx, "constraints": len(self.rows.lower),
                  "active_weeks": self.weeks, "representative_hours_optimized": len(self.reps) if self.network else 0,
                  "allow_shedding": self.allow_shedding, "objective_unit": "USD_above_intact_network_baseline",
                  "n_minus_one": self.n_minus_one,
                  "scipy_version": scipy.__version__, "numpy_version": np.__version__,
                  "source_revision": self.d.manifest["source_revision"],
                  "instance_manifest_sha256": digest(self.instance / "instance.json")}
        if result.x is None:
            return report, None
        activity = self.constraint.A @ result.x
        row_violation = np.maximum(self.constraint.lb - activity, activity - self.constraint.ub).max(initial=0)
        bounds_violation = max(np.max(lower - result.x, initial=0), np.max(result.x - upper, initial=0))
        integrality_violation = np.max(np.abs(result.x[:self.nx] - np.rint(result.x[:self.nx])), initial=0)
        report.update(max_row_violation=float(max(0, row_violation)),
                      max_bound_violation=float(max(0, bounds_violation)),
                      max_binary_fractionality=float(integrality_violation))
        if max(row_violation, bounds_violation) > 1e-4 or integrality_violation > 1e-6:
            raise RuntimeError("Solver returned an incumbent outside verification tolerances")
        starts = {self.jobs[j]["job_id"]: t for k, (j, t) in enumerate(self.starts) if result.x[k] > 0.5}
        check_schedule(self.jobs, self.crews, self.conflicts, starts)
        return report, starts

    def calendar_rows(self, starts):
        return [{"job_id": j["job_id"], "branch_id": j["branch_id"], "crew_area": j["crew_area"],
                 "start_week": starts[j["job_id"]],
                 "finish_week": starts[j["job_id"]] + j["duration_weeks"] - 1,
                 "duration_weeks": j["duration_weeks"]} for j in self.jobs]

    def evaluate(self, starts, full_hours=False, progress=False):
        """Rebuild fixed-outage LPs independently of the MILP's conditional equations."""
        check_schedule(self.jobs, self.crews, self.conflicts, starts)
        active = {t: tuple(j["branch_id"] for j in self.jobs
                          if starts[j["job_id"]] <= t < starts[j["job_id"]] + j["duration_weeks"])
                  for t in range(1, 53)}
        observations = ([{"hour_index": h, "week": h // 168 + 1, "weight_hours": 1}
                         for h in range(len(self.d.demand))] if full_hours else self.d.reps)
        weekly = {t: {"week": t, "cost_usd": 0.0, "baseline_usd": 0.0,
                      "incremental_usd": 0.0, "shed_mwh": 0.0} for t in range(1, 53)}
        audit = {"max_ac_flow_limit_violation_mw": 0.0, "max_dc_flow_limit_violation_mw": 0.0,
                 "max_outaged_branch_flow_mw": 0.0, "max_ac_loading_ratio": 0.0,
                 "max_dc_loading_ratio": 0.0, "max_equality_residual": 0.0}
        worst_hour, worst_branch = None, None
        security = {"mode": "preventive_ac_branch_n_minus_1", "hour_contingency_checks": 0,
                    "contingency_exceptions": sorted(self.d.contingency_exceptions) if self.n_minus_one else [],
                    "islanding_hour_contingency_checks": 0,
                    "max_post_contingency_overload_mw": 0.0,
                    "max_post_contingency_loading_ratio": 0.0,
                    "max_bridge_flow_mw": 0.0} if self.n_minus_one else None
        for count, rep in enumerate(observations, 1):
            hour, t, weight = int(rep["hour_index"]), int(rep["week"]), int(rep["weight_hours"])
            base = self.baseline_dispatch(hour)
            out = self.dispatch(hour, active[t])
            if security is not None:
                record = out["security_audit"]
                security["hour_contingency_checks"] += record["contingencies_checked"]
                security["islanding_hour_contingency_checks"] += record["islanding_contingencies_checked"]
                for field in ("max_post_contingency_overload_mw", "max_post_contingency_loading_ratio", "max_bridge_flow_mw"):
                    security[field] = max(security[field], record[field])
            if out["max_ac_loading_ratio"] > audit["max_ac_loading_ratio"]:
                worst_hour, worst_branch = hour, out["most_loaded_ac_branch"]
            for field in audit:
                audit[field] = max(audit[field], out[field])
            weekly[t]["cost_usd"] += weight * out["objective_usd_per_hour"]
            weekly[t]["baseline_usd"] += weight * base["objective_usd_per_hour"]
            weekly[t]["incremental_usd"] += weight * (out["objective_usd_per_hour"] - base["objective_usd_per_hour"])
            weekly[t]["shed_mwh"] += weight * out["shed_mw"]
            if progress and count % 2000 == 0:
                print(f"Verified {count}/{len(observations)} hourly dispatch states", flush=True)
        return {"resolution": "all_8736_hours" if full_hours else "156_representative_hours",
                "network_feasible": True,
                "total_cost_usd": sum(r["cost_usd"] for r in weekly.values()),
                "baseline_cost_usd": sum(r["baseline_usd"] for r in weekly.values()),
                "incremental_cost_usd": sum(r["incremental_usd"] for r in weekly.values()),
                "shed_mwh": sum(r["shed_mwh"] for r in weekly.values()),
                "security_audit": security,
                "flow_audit": dict(audit, most_loaded_ac_branch=worst_branch, most_loaded_ac_hour_index=worst_hour),
                "weekly": list(weekly.values())}


def optimize(instance="data/instances/s42_j10_k2_narrow", processed="data/processed",
             screening="data/screening/core10", output="results/core10",
             time_limit=120, relative_gap=1e-6, allow_shedding=False, full_hours=False, disp=False):
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    separable = ScheduleModel(instance, processed, screening, network=False, allow_shedding=allow_shedding)
    sep_report, sep_starts = separable.solve(time_limit, relative_gap, disp)
    write_json(out / "separable_solver.json", sep_report)
    if sep_starts is None:
        return {"separable": sep_report, "network": "not_run_without_separable_incumbent"}
    write_csv(out / "separable_calendar.csv", separable.calendar_rows(sep_starts))
    print("Separable scheduling solve complete", flush=True)
    model = ScheduleModel(instance, processed, screening, network=True, allow_shedding=allow_shedding)
    # Independent network evaluation may find the separable calendar infeasible.
    try:
        sep_eval = model.evaluate(sep_starts)
        sep_verification = {k: v for k, v in sep_eval.items() if k != "weekly"}
        write_csv(out / "separable_weekly_representative.csv", sep_eval["weekly"])
    except RuntimeError as exc:
        sep_verification = {"network_feasible": False, "reason": str(exc)}
    write_json(out / "separable_network_verification.json", sep_verification)
    net_report, net_starts = model.solve(time_limit, relative_gap, disp)
    write_json(out / "network_solver.json", net_report)
    if net_starts is None:
        return {"separable": sep_report, "network": net_report}
    write_csv(out / "network_calendar.csv", model.calendar_rows(net_starts))
    net_eval = model.evaluate(net_starts)
    net_verification = {k: v for k, v in net_eval.items() if k != "weekly"}
    if abs(net_eval["incremental_cost_usd"] - net_report["incumbent_incremental_usd"]) > 0.02:
        raise RuntimeError("MILP objective disagrees with independent fixed-outage dispatch evaluation")
    write_csv(out / "network_weekly_representative.csv", net_eval["weekly"])
    write_json(out / "network_independent_verification.json", net_verification)
    summary = {"instance_id": Path(instance).name, "allow_shedding": allow_shedding,
               "separable": {"solver": sep_report, "network_evaluation": sep_verification},
               "network_coupled": {"solver": net_report, "network_evaluation": net_verification}}
    if sep_verification["network_feasible"]:
        summary["representative_cost_saving_usd"] = sep_verification["incremental_cost_usd"] - net_eval["incremental_cost_usd"]
    if full_hours:
        for name, starts in (("network_coupled", net_starts), ("separable", sep_starts)):
            print(f"Evaluating {name} on all 8,736 hours", flush=True)
            try:
                evaluation = model.evaluate(starts, full_hours=True, progress=True)
                summary[name]["full_hour_evaluation"] = {k: v for k, v in evaluation.items() if k != "weekly"}
                write_csv(out / f"{name}_weekly_full_hour.csv", evaluation["weekly"])
            except RuntimeError as exc:
                summary[name]["full_hour_evaluation"] = {"network_feasible": False, "reason": str(exc)}
        if all(summary[name]["full_hour_evaluation"]["network_feasible"] for name in ("network_coupled", "separable")):
            summary["full_hour_cost_saving_usd"] = summary["separable"]["full_hour_evaluation"]["incremental_cost_usd"] - summary["network_coupled"]["full_hour_evaluation"]["incremental_cost_usd"]
    write_json(out / "comparison.json", summary)
    return summary
