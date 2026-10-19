"""Exact weekly-configuration reformulation for small maintenance job sets.

Every coefficient is a joint DC dispatch optimum, never a sum of single outages.
The exponential enumeration is useful for small instances, not a scalable default.
"""
import itertools
import json
import time
from collections import Counter
from pathlib import Path

import numpy as np

from .io import write_csv, write_json
from .scheduling import ScheduleModel


class ConfigurationModel(ScheduleModel):
    def __init__(self, instance="data/instances/s42_j10_k2_narrow", processed="data/processed",
                 screening="data/screening/core10", allow_shedding=False):
        started = time.perf_counter()
        # Calendar constraints are identical in all formulations. The separable
        # coefficients loaded by the parent are discarded, not used as joint costs.
        super().__init__(instance, processed, screening, network=False, allow_shedding=allow_shedding)
        self.model_label, self.network = "network_coupled_configuration", True
        self.configurations = []
        self.infeasible_configurations = 0
        for week in self.weeks:
            eligible = [i for i, job in enumerate(self.jobs) if self.active_starts[(i, week)]]
            reps = [r for r in self.reps if int(r["week"]) == week]
            baseline = sum(int(r["weight_hours"]) * self.dispatch(int(r["hour_index"]))["objective_usd_per_hour"] for r in reps)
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
        self.nvars += len(self.configurations)
        self.objective = np.zeros(self.nvars)
        self.lower = np.r_[self.lower, np.zeros(len(self.configurations))]
        self.upper = np.r_[self.upper, np.ones(len(self.configurations))]
        # z variables can be continuous: binary starts imply binary weekly activity.
        # A convex combination can match that 0/1 activity vector only if all mass
        # is on its unique identical outage subset.
        self.integrality = np.r_[self.integrality, np.zeros(len(self.configurations), dtype=np.int32)]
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
                           screening="data/screening/core10", output="results/core10_configuration",
                           time_limit=120, relative_gap=1e-6, allow_shedding=False, full_hours=False, disp=False):
    path = Path(output)
    path.mkdir(parents=True, exist_ok=True)
    model = ConfigurationModel(instance, processed, screening, allow_shedding)
    write_csv(path / "configuration_costs.csv", [{"week": c["week"], "outage_branches": " ".join(c["branches"]),
               "cost_usd": c["cost_usd"], "incremental_usd": c["incremental_usd"]} for c in model.configurations])
    report, starts = model.solve(time_limit, relative_gap, disp)
    report.update(preprocessing_seconds=model.preprocessing_seconds,
                  feasible_weekly_configurations=len(model.configurations),
                  excluded_electrically_infeasible_configurations=model.infeasible_configurations,
                  preprocessing_dispatch_lps=len(model.oracle_cache))
    write_json(path / "solver.json", report)
    if starts is None:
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
