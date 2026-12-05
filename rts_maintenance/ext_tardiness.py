"""Soft deadlines: trade network cost against tardiness.

Each job may finish up to ``slack`` weeks after its deadline d_j. Tardiness is
T_j = max(0, s_j + p_j - 1 - d_j) and the objective is

    sum_t [Q_t(S) - Q_t(empty)] z_tS + lambda * sum_j w_j T_j      (USD)

with lambda in USD per job-week of lateness. Instances are hash-validated, so
the relaxed model rebuilds the start sets, the active-week table and the weekly
configuration enumeration from the instance files with extended windows. The
copied logic is the non-network, non-N-1 path of ``ScheduleModel.__init__`` and
the enumeration loop of ``ConfigurationModel.__init__``. With ``slack = 0`` the
model reproduces ``ConfigurationModel`` (checked in ``verify_reproduction``).

Run: python -m rts_maintenance.ext_tardiness [--full]
(--full prices every configuration on all 8,736 hours.)
"""
import itertools
import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

from .configuration import ConfigurationModel
from .io import read_csv, write_csv
from .power import Dispatch
from .scheduling import Rows
from .synthesize import validate_instance

OUT = Path("results/extensions/tardiness")
LAMBDAS = [0, 250, 500, 1000, 2000, 3000, 5000, 7500, 10000, 12500, 15000, 17500, 20000, 25000, 30000, 40000, 50000, 100000]


class TardyModel(ConfigurationModel):
    """Configuration MILP with windows [r_j, d_j + slack] and a tardiness penalty."""

    def __init__(self, instance="data/instances/s42_j10_k2_narrow", processed="data/processed",
                 slack=4, max_week=52, log=None, full_hour_pricing=False):
        started = time.perf_counter()
        validate_instance(instance, processed)
        self.instance, self.processed = Path(instance), Path(processed)
        self.n_minus_one = False
        self.d = Dispatch(processed)
        self.full_hour_pricing = full_hour_pricing
        if full_hour_pricing:
            # Every hour of 2020 stands for itself, as in ScheduleModel(full_hour_pricing=True).
            self.d.reps = [{"hour_index": h, "week": h // 168 + 1, "weight_hours": 1}
                           for h in range(len(self.d.demand))]
        self.slack = slack
        self.jobs = read_csv(self.instance / "jobs.csv")
        for job in self.jobs:
            for key in ("duration_weeks", "crew_area", "crew_demand", "release_week", "deadline_week"):
                job[key] = int(job[key])
            job["due_week"] = job["deadline_week"]                      # d_j from the instance
            job["deadline_week"] = min(max_week, job["due_week"] + slack)  # relaxed d_j + L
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
        self.network, self.allow_shedding = True, False
        self.model_label = "soft_deadline_configuration"
        self.scale = 1000.0
        self.oracle_cache, self.baseline_cache = {}, {}
        self.baseline_active = 0.0
        self.nvars = self.nx + self.ny
        self.objective = np.zeros(self.nvars)
        self.integrality = np.zeros(self.nvars, dtype=np.int32)
        self.integrality[:self.nx] = 1
        self.lower, self.upper = np.zeros(self.nvars), np.ones(self.nvars)
        self.rows = Rows()
        self.build_calendar()
        self.configurations, self.infeasible_configurations = [], 0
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
                    if full_hour_pricing:  # lean pricing: no per-LP cache (hundreds of thousands of LPs)
                        total = sum(self.d.solve(int(r["hour_index"]), branches)["objective_usd_per_hour"] for r in reps)
                    else:
                        total = sum(int(r["weight_hours"]) * self.dispatch(int(r["hour_index"]), branches)["objective_usd_per_hour"] for r in reps)
                except RuntimeError as exc:
                    if "infeasible" not in str(exc).lower():
                        raise
                    self.infeasible_configurations += 1
                    continue
                self.configurations.append({"week": week, "jobs": selected, "branches": branches,
                                            "cost_usd": total, "incremental_usd": total - baseline})
            if log:
                log(f"week {week}: {len(self.configurations)} configs, {len(self.oracle_cache)} LPs, "
                    f"{time.perf_counter() - started:.0f}s")
        old_size = self.nvars
        extra = len(self.configurations)
        self.nvars += extra
        self.lower = np.r_[self.lower, np.zeros(extra)]
        self.upper = np.r_[self.upper, np.ones(extra)]
        self.integrality = np.r_[self.integrality, np.zeros(extra, dtype=np.int32)]
        self.network_objective = np.zeros(self.nvars)
        for k, config in enumerate(self.configurations):
            self.network_objective[old_size + k] = config["incremental_usd"] / self.scale
        for week in self.weeks:
            indices = [(old_size + k, c) for k, c in enumerate(self.configurations) if c["week"] == week]
            self.rows.add([(k, 1) for k, _ in indices], 1, 1)
            for i in range(len(self.jobs)):
                self.rows.add([(self.y(i, week), 1)] + [(k, -1) for k, c in indices if i in c["jobs"]], 0, 0)
        self.constraint = self.rows.constraint(self.nvars)
        # Tardiness (weeks) of each start column.
        self.tardiness = np.zeros(self.nvars)
        for k, (i, s) in enumerate(self.starts):
            job = self.jobs[i]
            self.tardiness[k] = max(0, s + job["duration_weeks"] - 1 - job["due_week"])
        self.objective = self.network_objective.copy()
        self.preprocessing_seconds = time.perf_counter() - started

    # -- objective and solution handling ---------------------------------
    def set_objective(self, lam, weighting="unit"):
        """lam in USD per weighted job-week; weighting 'unit' (w_j=1) or 'duration' (w_j=p_j)."""
        w = np.zeros(self.nvars)
        for k, (i, _) in enumerate(self.starts):
            w[k] = 1.0 if weighting == "unit" else self.jobs[i]["duration_weeks"]
        self.objective = self.network_objective + lam * w * self.tardiness / self.scale

    def solve_with(self, lam, weighting="unit", max_start_week=None, time_limit=300):
        """Solve with tardiness weight ``lam``; returns (report, starts)."""
        self.set_objective(lam, weighting)
        return self.solve(time_limit, 1e-9)

    def tardiness_of(self, starts):
        per_job = {}
        for j in self.jobs:
            s = starts[j["job_id"]]
            per_job[j["job_id"]] = max(0, s + j["duration_weeks"] - 1 - j["due_week"])
        return per_job

    def representative_network_cost(self, starts):
        """sum_t Q_t - Q_t(empty) from the configuration table (representative hours)."""
        table = {(c["week"], frozenset(c["jobs"])): c["incremental_usd"] for c in self.configurations}
        total = 0.0
        for t in self.weeks:
            active = frozenset(i for i, j in enumerate(self.jobs)
                               if starts[j["job_id"]] <= t < starts[j["job_id"]] + j["duration_weeks"])
            total += table[(t, active)]
        return total


def solve_hard(model, weighting="unit", time_limit=300):
    """Hard deadlines d_j: forbid starts that finish late (same model, ub = 0)."""
    saved = model.upper.copy()
    for k, (i, s) in enumerate(model.starts):
        if model.tardiness[k] > 0:
            model.upper[k] = 0
    model.set_objective(0.0, weighting)
    try:
        return model.solve(time_limit, 1e-9)
    finally:
        model.upper = saved


def verify_reproduction(instance, screening, log=print):
    """With slack 0 the copied logic must match the library ConfigurationModel."""
    mine = TardyModel(instance, slack=0)
    ref = ConfigurationModel(instance, "data/processed", screening)
    assert len(mine.configurations) == len(ref.configurations), (len(mine.configurations), len(ref.configurations))
    assert mine.starts == ref.starts and mine.weeks == ref.weeks
    diff = max(abs(a["incremental_usd"] - b["incremental_usd"]) for a, b in zip(mine.configurations, ref.configurations))
    _, s1 = mine.solve(120, 1e-9)
    r2, s2 = ref.solve(120)
    log(f"reproduction {Path(instance).name}: configs {len(mine.configurations)}, max |cost diff| {diff:.3e}, "
        f"hard calendars equal: {s1 == s2}, objectives {mine.representative_network_cost(s1):.2f} vs "
        f"{r2['incumbent_incremental_usd']:.2f}")
    return {"configs": len(mine.configurations), "max_cost_diff_usd": diff,
            "mine_rep_usd": mine.representative_network_cost(s1), "ref_rep_usd": r2["incumbent_incremental_usd"],
            "same_calendar": s1 == s2}


def run_instance(name, slack=4, lambdas=LAMBDAS, weightings=("unit", "duration"), log=print, full_hour_pricing=False):
    instance = f"data/instances/{name}"
    model = TardyModel(instance, slack=slack, log=log, full_hour_pricing=full_hour_pricing)
    log(f"{name}: {len(model.configurations)} configs, {model.nx} start columns, "
        f"{model.preprocessing_seconds:.0f}s preprocessing, {len(model.oracle_cache)} LPs")
    rows, replay_cache = [], {}

    def replay(starts):
        key = tuple(sorted(starts.items()))
        if key not in replay_cache:
            t0 = time.perf_counter()
            ev = model.evaluate(starts, full_hours=True)
            replay_cache[key] = ev
            log(f"  replayed new calendar in {time.perf_counter() - t0:.0f}s: full-year {ev['incremental_cost_usd']:.0f} USD, "
                f"shed {ev['shed_mwh']:.3g} MWh")
        return replay_cache[key]

    def record(label, lam, weighting, report, starts, hard=False):
        per_job = model.tardiness_of(starts)
        ev = replay(starts)
        rep_cost = model.representative_network_cost(starts)
        row = {"instance": name, "weighting": weighting, "lambda_usd_per_job_week": lam, "hard_deadlines": hard,
               "label": label, "rep_network_cost_usd": rep_cost,
               "full_year_cost_usd": ev["incremental_cost_usd"], "shed_mwh_full_year": ev["shed_mwh"],
               "total_tardiness_job_weeks": sum(per_job.values()),
               "weighted_tardiness": sum(per_job[j["job_id"]] * (1 if weighting == "unit" else j["duration_weeks"]) for j in model.jobs),
               "late_jobs": sum(1 for v in per_job.values() if v > 0),
               "max_tardiness_weeks": max(per_job.values()),
               "milp_objective_usd": report["incumbent_incremental_usd"], "mip_gap": report["reported_mip_gap"],
               "solve_seconds": report["solve_seconds"],
               "starts": {k: int(v) for k, v in starts.items()}, "tardiness": per_job}
        if not hard and abs(report["incumbent_incremental_usd"] - (rep_cost + lam * row["weighted_tardiness"])) > 0.05:
            raise RuntimeError("MILP objective disagrees with table cost plus penalty")
        rows.append(row)
        log(f"  {label} lam={lam} {weighting}: rep {rep_cost:.0f}, full-year {row['full_year_cost_usd']:.0f}, "
            f"tardiness {row['total_tardiness_job_weeks']}, late {row['late_jobs']}")
        return row

    for weighting in weightings:
        report, starts = solve_hard(model, weighting)
        record("hard", None, weighting, report, starts, hard=True)
        for lam in lambdas:
            report, starts = model.solve_with(lam, weighting)
            if starts is None:
                raise RuntimeError(f"no solution at lambda {lam}")
            record("soft", lam, weighting, report, starts)
        # tie-break at lambda = 0+: least tardiness among (near) cost-optimal calendars
        report, starts = model.solve_with(0.01, weighting)
        record("soft_0plus", 0.01, weighting, report, starts)
    meta = {"instance": name, "slack_weeks": slack, "configurations": len(model.configurations),
            "start_columns": model.nx, "active_weeks": model.weeks,
            "electrically_infeasible_configs": model.infeasible_configurations,
            "preprocessing_seconds": model.preprocessing_seconds, "pricing_lps": len(model.oracle_cache),
            "distinct_calendars_replayed": len(replay_cache)}
    return meta, rows, model


def main(names=("s42_j10_k2_narrow", "s43_j10_k2_narrow")):
    """Default: representative-hour pricing. ``--full`` prices every configuration on all 8,736 hours."""
    full = "--full" in sys.argv
    tag = "_full" if full else ""
    OUT.mkdir(parents=True, exist_ok=True)
    log = lambda s: print(s, flush=True)
    result = {"lambdas": LAMBDAS, "slack_weeks": 4, "pricing": "all_8736_hours" if full else "156_representative_hours",
              "instances": {}}
    if not full:
        result["reproduction"] = verify_reproduction("data/instances/s42_j10_k2_narrow", "data/screening/core10", log)
    for name in names:
        meta, rows, _ = run_instance(name, log=log, full_hour_pricing=full)
        result["instances"][name] = {"meta": meta, "rows": rows}
        flat = [{k: v for k, v in r.items() if k not in ("starts", "tardiness")} for r in rows]
        write_csv(OUT / f"{name}{tag}_pareto.csv", flat)
        (OUT / f"summary{tag}.json").write_text(json.dumps(result, indent=1, default=str))
    return result


if __name__ == "__main__":
    main()
