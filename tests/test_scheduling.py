"""Independent enumeration and fixed-calendar checks of both network formulations."""
import itertools
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from rts_maintenance.io import digest, read_csv, write_csv, write_json
from rts_maintenance.synthesize import safe_big_m


@unittest.skipUnless(Path("data/processed/manifest.json").is_file(), "Run fetch and prepare")
class SchedulingTests(unittest.TestCase):
    def toy_instance(self, root):
        """Two real parallel branches, each one week, with only two possible starts."""
        from rts_maintenance.power import Dispatch
        instance, screening = root / "two_jobs", root / "screening"
        instance.mkdir()
        screening.mkdir()
        jobs = [{"job_id": "a", "branch_id": "A32-1", "crew_area": 1, "duration_weeks": 1,
                 "crew_demand": 1, "release_week": 6, "deadline_week": 7},
                {"job_id": "b", "branch_id": "A32-2", "crew_area": 1, "duration_weeks": 1,
                 "crew_demand": 1, "release_week": 6, "deadline_week": 7}]
        write_csv(instance / "jobs.csv", jobs)
        write_csv(instance / "crews.csv", [{"area": a, "week": t, "available_crews": 2}
                  for a in (1, 2, 3) for t in range(1, 53)])
        write_csv(instance / "conflicts.csv", [], ["job_1", "job_2", "reason", "origin"])
        write_csv(instance / "eligible_starts.csv", [{"job_id": j["job_id"], "start_week": t}
                  for j in jobs for t in (6, 7)])
        write_csv(instance / "feasible_calendar.csv", [{"job_id": "a", "start_week": 6}, {"job_id": "b", "start_week": 7}])
        write_csv(instance / "branch_big_m.csv", safe_big_m(read_csv("data/processed/branches.csv"), {"A32-1", "A32-2"}))
        write_json(instance / "instance.json", {"instance_id": "two_jobs", "n_jobs": 2,
                   "processed_manifest_sha256": digest("data/processed/manifest.json"),
                   "files": {p.name: digest(p) for p in instance.iterdir()}})
        dispatch = Dispatch()
        costs = []
        for j in jobs:
            for week in (6, 7):
                value = 0.0
                for rep in dispatch.reps:
                    if int(rep["week"]) != week:
                        continue
                    h, weight = int(rep["hour_index"]), int(rep["weight_hours"])
                    base = dispatch.solve(h, allow_shedding=False)["objective_usd_per_hour"]
                    out = dispatch.solve(h, [j["branch_id"]], allow_shedding=False)["objective_usd_per_hour"]
                    value += weight * (out - base)
                costs.append({"job_id": j["job_id"], "start_week": week, "incremental_cost_usd": value})
        write_csv(screening / "separable_start_costs.csv", costs)
        write_csv(screening / "single_outage_weekly.csv", [{"total_shed_mwh": 0}])
        write_json(screening / "screening_report.json", {"instance_manifest_sha256": digest(instance / "instance.json")})
        return instance, screening

    @staticmethod
    def oracle_increment(model, starts):
        value = 0.0
        for rep in model.reps:
            h, t, weight = int(rep["hour_index"]), int(rep["week"]), int(rep["weight_hours"])
            outages = [j["branch_id"] for j in model.jobs if starts[j["job_id"]] <= t < starts[j["job_id"]] + j["duration_weeks"]]
            value += weight * (model.dispatch(h, outages)["objective_usd_per_hour"] - model.baseline_dispatch(h)["objective_usd_per_hour"])
        return value

    def test_direct_and_configuration_optima_equal_exhaustive_enumeration(self):
        from rts_maintenance.scheduling import ScheduleModel
        from rts_maintenance.configuration import ConfigurationModel
        with tempfile.TemporaryDirectory() as temp:
            instance, screening = self.toy_instance(Path(temp))
            direct = ScheduleModel(instance, screening=screening)
            brute_force = min(self.oracle_increment(direct, {"a": a, "b": b})
                              for a, b in itertools.product((6, 7), repeat=2))
            direct_report, direct_starts = direct.solve(time_limit=20)
            self.assertEqual(direct_report["status"], 0)
            self.assertAlmostEqual(direct_report["incumbent_incremental_usd"], brute_force, places=3)
            self.assertAlmostEqual(self.oracle_increment(direct, direct_starts), brute_force, places=3)
            config = ConfigurationModel(instance, screening=screening)
            report, starts = config.solve(time_limit=20)
            self.assertEqual(report["status"], 0)
            self.assertAlmostEqual(report["incumbent_incremental_usd"], brute_force, places=3)
            self.assertAlmostEqual(self.oracle_increment(config, starts), brute_force, places=3)

    def test_hard_service_is_infeasible_when_all_generation_is_removed(self):
        from rts_maintenance.scheduling import ScheduleModel
        with tempfile.TemporaryDirectory() as temp:
            instance, screening = self.toy_instance(Path(temp))
            model = ScheduleModel(instance, screening=screening)
            for h in range(len(model.reps)):
                offset = model.nx + model.ny + h * model.d.nvars
                model.upper[offset:offset + model.d.ng] = 0
            report, starts = model.solve(time_limit=10)
            self.assertEqual(report["status"], 2)
            self.assertIsNone(starts)

    def test_secure_configuration_matches_feasible_calendar_enumeration(self):
        from rts_maintenance.configuration import ConfigurationModel
        from rts_maintenance.security import SecurityDispatch

        class TwoWeekDispatch(SecurityDispatch):
            def __init__(self, processed):
                super().__init__(processed)
                # Isolate integration of the calendar and secure dispatch from
                # the known annual baseline supply failures in weeks 29/30/33.
                self.reps = [r for r in self.reps if int(r["week"]) in (1, 6, 7)]

        with tempfile.TemporaryDirectory() as temp:
            instance, screening = self.toy_instance(Path(temp))
            with patch("rts_maintenance.security.SecurityDispatch", TwoWeekDispatch):
                model = ConfigurationModel(instance, screening=screening, n_minus_one=True)
            costs = []
            for a, b in itertools.product((6, 7), repeat=2):
                try:
                    costs.append(model.evaluate({"a": a, "b": b})["incremental_cost_usd"])
                except RuntimeError as exc:
                    if "infeasible" not in str(exc).lower():
                        raise
            self.assertTrue(costs)
            report, starts = model.solve(time_limit=20)
            self.assertEqual(report["status"], 0)
            self.assertAlmostEqual(report["incumbent_incremental_usd"], min(costs), places=3)
            evaluation = model.evaluate(starts)
            self.assertAlmostEqual(evaluation["incremental_cost_usd"], min(costs), places=3)
            self.assertGreater(model.fixed_security_increment_usd, 0)
            self.assertGreater(evaluation["security_audit"]["hour_contingency_checks"], 0)

    def test_fixed_core_calendar_matches_independent_dispatch(self):
        from rts_maintenance.scheduling import ScheduleModel
        model = ScheduleModel()
        starts = {r["job_id"]: int(r["start_week"]) for r in read_csv("data/instances/s42_j10_k2_narrow/feasible_calendar.csv")}
        report, returned = model.solve(time_limit=20, fixed_starts=starts)
        self.assertEqual(report["status"], 0)
        self.assertEqual(returned, starts)
        self.assertAlmostEqual(report["incumbent_incremental_usd"], self.oracle_increment(model, starts), places=3)


if __name__ == "__main__":
    unittest.main()
