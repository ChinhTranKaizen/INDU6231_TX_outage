"""Exact weekly-configuration reformulation for small maintenance job sets.

Every coefficient is a joint DC dispatch optimum, never a sum of single outages.
The exponential enumeration is useful for small instances, not a scalable default.
"""
import itertools
import time
from collections import Counter
from pathlib import Path

import numpy as np

from .io import write_csv, write_json
from .scheduling import ScheduleModel


class ConfigurationModel(ScheduleModel):
    def build_separable(self, screening):
        # This formulation needs only calendar constraints from the parent.
        # Its objective uses joint dispatch costs, never screened single outages.
        pass

    def __init__(self, instance="data/instances/s42_j10_k2_narrow", processed="data/processed",
                 screening="data/screening/core10", allow_shedding=False, n_minus_one=False, strict_contingencies=False,
                 contingency_exceptions=None, full_hour_pricing=False):
        started = time.perf_counter()
        super().__init__(instance, processed, screening, network=False, allow_shedding=allow_shedding,
                         n_minus_one=n_minus_one, strict_contingencies=strict_contingencies,
                         contingency_exceptions=contingency_exceptions, full_hour_pricing=full_hour_pricing)
        self.model_label = "preventive_n_minus_1_configuration" if n_minus_one else "network_coupled_configuration"
        self.network = True
        self.configurations = []
        self.infeasible_configurations = 0
        self.fixed_week_security_failures = []
        self.fixed_security_increment_usd = 0.0
        if n_minus_one:
            # Outside every job's window there is exactly one possible topology:
            # the intact network. A failed fixed-hour security LP proves the
            # entire scheduling problem infeasible, independent of the calendar.
            for rep in self.d.reps:
                if int(rep["week"]) in self.week_position:
                    continue
                try:
                    hour = int(rep["hour_index"])
                    secure = self.dispatch(hour)
                    self.fixed_security_increment_usd += int(rep["weight_hours"]) * (
                        secure["objective_usd_per_hour"] - self.baseline_dispatch(hour)["objective_usd_per_hour"])
                except RuntimeError as exc:
                    if "infeasible" not in str(exc).lower():
                        raise
                    self.fixed_week_security_failures.append({"week": int(rep["week"]),
                        "hour_index": int(rep["hour_index"]), "reason": str(exc)})
            if self.fixed_week_security_failures:
                self.objective[:] = 0
                self.rows.add([], 1, 1)  # Required fixed-hour secure dispatch does not exist.
                self.constraint = self.rows.constraint(self.nvars)
                self.preprocessing_seconds = time.perf_counter() - started
                return
        for week in self.weeks:
            eligible = [i for i, job in enumerate(self.jobs) if self.active_starts[(i, week)]]
            reps = [r for r in self.reps if int(r["week"]) == week]
            baseline = sum(int(r["weight_hours"]) * self.baseline_dispatch(int(r["hour_index"]))["objective_usd_per_hour"] for r in reps)
            for bits in itertools.product((0, 1), repeat=len(eligible)):
                selected = [i for i, bit in zip(eligible, bits) if bit]
                selected_ids = {self.jobs[i]["job_id"] for i in selected}
                use = Counter()
                for i in selected:
                    use[self.jobs[i]["crew_area"]] += self.jobs[i]["crew_demand"]
                if any(value > self.crews[(area, week)] for area, value in use.items()):
                    continue
                if any(pair["job_1"] in selected_ids and pair["job_2"] in selected_ids for pair in self.conflicts):
                    continue
                branches = [self.jobs[i]["branch_id"] for i in selected]
                try:
                    total = sum(int(r["weight_hours"]) * self.dispatch(int(r["hour_index"]), branches)["objective_usd_per_hour"] for r in reps)
                except RuntimeError as exc:
                    if "infeasible" not in str(exc).lower():
                        raise
                    self.infeasible_configurations += 1
                    continue
                self.configurations.append({"week": week, "jobs": selected,
                                             "branches": branches, "cost_usd": total,
                                             "incremental_usd": total - baseline})
        old_size = self.nvars
        extra = len(self.configurations) + int(n_minus_one)
        self.nvars += extra
        self.objective = np.zeros(self.nvars)
        self.lower = np.r_[self.lower, np.zeros(extra)]
        self.upper = np.r_[self.upper, np.ones(extra)]
        # z variables can be continuous: binary starts imply binary weekly activity.
        # A convex combination can match that 0/1 activity vector only if all mass
        # is on its unique identical outage subset.
        self.integrality = np.r_[self.integrality, np.zeros(extra, dtype=np.int32)]
        if n_minus_one:
            self.lower[-1] = self.upper[-1] = 1
            self.objective[-1] = self.fixed_security_increment_usd / self.scale
        for k, config in enumerate(self.configurations):
            self.objective[old_size + k] = config["incremental_usd"] / self.scale
        for week in self.weeks:
            indices = [(old_size + k, config) for k, config in enumerate(self.configurations) if config["week"] == week]
            self.rows.add([(k, 1) for k, _ in indices], 1, 1)
            for i in range(len(self.jobs)):
                self.rows.add([(self.y(i, week), 1)] + [(k, -1) for k, config in indices if i in config["jobs"]], 0, 0)
        self.constraint = self.rows.constraint(self.nvars)
        self.preprocessing_seconds = time.perf_counter() - started


def optimize_configuration(instance="data/instances/s42_j10_k2_narrow", processed="data/processed",
                           screening="data/screening/core10", output=None,
                           time_limit=120, relative_gap=1e-6, allow_shedding=False, full_hours=False, disp=False,
                           n_minus_one=False, strict_contingencies=False, contingency_exceptions=None):
    from .security import DEFAULT_SECURE_OUTPUT, exception_reasons
    if not n_minus_one and (strict_contingencies or contingency_exceptions is not None):
        raise ValueError("Contingency options require --n-minus-one")
    if n_minus_one and output is None and contingency_exceptions is not None:
        raise ValueError("Pass --output for a non-default exception list so the default-policy results are not overwritten")
    secure_output = "results/n_minus_one/core10" if strict_contingencies else f"{DEFAULT_SECURE_OUTPUT}/core10"
    path = Path(output or (secure_output if n_minus_one else "results/core10_configuration"))
    path.mkdir(parents=True, exist_ok=True)
    model = ConfigurationModel(instance, processed, screening, allow_shedding, n_minus_one, strict_contingencies,
                               contingency_exceptions)
    write_csv(path / "configuration_costs.csv", [{"week": c["week"], "outage_branches": " ".join(c["branches"]),
               "cost_usd": c["cost_usd"], "incremental_usd": c["incremental_usd"]} for c in model.configurations],
               ["week", "outage_branches", "cost_usd", "incremental_usd"])
    report, starts = model.solve(time_limit, relative_gap, disp)
    report.update(preprocessing_seconds=model.preprocessing_seconds,
                  feasible_weekly_configurations=len(model.configurations),
                  excluded_electrically_infeasible_configurations=model.infeasible_configurations,
                  fixed_week_security_failures=model.fixed_week_security_failures,
                  fixed_week_security_increment_usd=None if model.fixed_week_security_failures else model.fixed_security_increment_usd,
                  configuration_enumeration_skipped=bool(model.fixed_week_security_failures),
                  preprocessing_dispatch_states_cached=len(model.oracle_cache),
                  preprocessing_dispatch_lps=(model.d.lp_solves + len(model.baseline_cache)) if n_minus_one else len(model.oracle_cache))
    if n_minus_one:
        report["security_policy"] = {"contingencies": "each_additional_in_service_AC_branch",
            "contingency_exceptions": sorted(model.d.contingency_exceptions),
            "contingency_exception_reasons": exception_reasons(model.d.contingency_exceptions),
            "include_islanding": True, "emergency_redispatch": False,
            "allow_shedding": False, "ratings": "source_continuous",
            "objective_baseline": "ordinary_intact_network"}
    write_json(path / "solver.json", report)
    if starts is None:
        write_json(path / "result.json", {"solver": report, "calendar": None,
                   "reason": "Fixed weeks cannot satisfy N-1" if model.fixed_week_security_failures else report["message"]})
        return report
    write_csv(path / "calendar.csv", model.calendar_rows(starts))
    evaluated = model.evaluate(starts)
    if abs(evaluated["incremental_cost_usd"] - report["incumbent_incremental_usd"]) > 0.02:
        raise RuntimeError("Configuration objective disagrees with fixed-outage LP evaluation")
    write_csv(path / "weekly_representative.csv", evaluated["weekly"])
    summary = {"solver": report, "representative_evaluation": {k: v for k, v in evaluated.items() if k != "weekly"}}
    if full_hours:
        print("Checking exact configuration optimum on all 8,736 actual hours", flush=True)
        try:
            full = model.evaluate(starts, full_hours=True, progress=True)
            write_csv(path / "weekly_full_hour.csv", full["weekly"])
            summary["full_hour_evaluation"] = {k: v for k, v in full.items() if k != "weekly"}
        except RuntimeError as exc:
            summary["full_hour_evaluation"] = {"network_feasible": False, "reason": str(exc)}
    write_json(path / "result.json", summary)
    return summary
