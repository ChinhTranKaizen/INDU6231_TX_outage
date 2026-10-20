"""Behavioral checks for the scientific input contract and feasibility claims."""
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from rts_maintenance.io import digest, read_csv, write_csv
from rts_maintenance.prepare import full_load_heat_rate, representatives, timestamp
from rts_maintenance.synthesize import check_schedule, connected, create_instance, safe_big_m, validate_instance


class MathematicalContractTests(unittest.TestCase):
    def test_heat_rate_integrates_output_segments(self):
        curve = {"GEN UID": "toy", "Output_pct_0": "0.5", "HR_avg_0": "10000",
                 "Output_pct_1": "1", "HR_incr_1": "6000"}
        # 50 MW at average 10,000 plus 50 MW at incremental 6,000 => 8,000 BTU/kWh.
        self.assertEqual(full_load_heat_rate(curve), 8000)
        self.assertEqual(full_load_heat_rate(curve) * 2 / 1000, 16)

    def test_bad_heat_curve_rejected(self):
        curve = {"GEN UID": "toy", "Output_pct_0": "0.5", "HR_avg_0": "10000",
                 "Output_pct_1": "0.4", "HR_incr_1": "6000"}
        with self.assertRaises(ValueError):
            full_load_heat_rate(curve)

    def test_representative_weights_and_extremes(self):
        values = np.tile(np.arange(168, dtype=float), 52)
        rows, assignments = representatives(values)
        self.assertEqual(len(rows), 156)
        self.assertEqual(len(assignments), 8736)
        for week in range(1, 53):
            group = [r for r in rows if r["week"] == week]
            self.assertEqual(sum(r["weight_hours"] for r in group), 168)
            self.assertEqual([r["net_load_mw"] for r in group], [0, 83, 167])

    def test_tied_net_loads_still_have_three_positive_weights(self):
        rows, _ = representatives(np.zeros(8736))
        self.assertTrue(all(r["weight_hours"] >= 1 for r in rows))
        self.assertEqual(sum(r["weight_hours"] for r in rows), 8736)

    def test_hour_ending_period_maps_to_hour_start(self):
        value = timestamp({"Year": "2020", "Month": "2", "Day": "29", "Period": "24"})
        self.assertEqual(value.isoformat(), "2020-02-29T23:00:00")

    @staticmethod
    def triangle():
        return [{"branch_id": "switch", "from_index": 0, "to_index": 1, "rating_mw": 99, "b_mw_per_rad": 5},
                {"branch_id": "fixed1", "from_index": 0, "to_index": 2, "rating_mw": 10, "b_mw_per_rad": 2},
                {"branch_id": "fixed2", "from_index": 2, "to_index": 1, "rating_mw": 8, "b_mw_per_rad": 4}]

    def test_cut_sets_are_detected(self):
        self.assertTrue(connected(self.triangle(), ["switch"]))
        self.assertFalse(connected(self.triangle(), ["switch", "fixed1"]))

    def test_big_m_comes_from_fixed_network_path(self):
        bounds = safe_big_m(self.triangle(), ["switch"])
        # Fixed path: |theta0-theta1| <= 10/2 + 8/4 = 7; M = 5 * 7.
        self.assertAlmostEqual(bounds[0]["angle_difference_bound_rad"], 7)
        self.assertAlmostEqual(bounds[0]["big_m_mw"], 35, places=6)
        with self.assertRaises(ValueError):
            safe_big_m(self.triangle(), ["switch", "fixed1"])

    def test_calendar_checks_windows_crews_and_conflicts(self):
        jobs = [{"job_id": "a", "crew_area": 1, "crew_demand": 1, "duration_weeks": 2, "release_week": 1, "deadline_week": 4},
                {"job_id": "b", "crew_area": 1, "crew_demand": 1, "duration_weeks": 2, "release_week": 1, "deadline_week": 4}]
        crews = {(1, t): 1 for t in range(1, 53)}
        self.assertTrue(check_schedule(jobs, crews, [], {"a": 1, "b": 3}))
        with self.assertRaises(ValueError):
            check_schedule(jobs, crews, [], {"a": 1, "b": 2})
        crews = {(1, t): 2 for t in range(1, 53)}
        self.assertTrue(check_schedule(jobs, crews, [], {"a": 1, "b": 2}))
        with self.assertRaises(ValueError):
            check_schedule(jobs, crews, [{"job_1": "a", "job_2": "b"}], {"a": 1, "b": 2})
        with self.assertRaises(ValueError):
            check_schedule(jobs, crews, [], {"a": 1, "b": 4})


@unittest.skipUnless(Path("data/processed/manifest.json").is_file(), "Run fetch and prepare for integration tests")
class IntegrationTests(unittest.TestCase):
    def test_every_suite_witness_is_valid(self):
        index = Path("data/instances/index.csv")
        self.assertTrue(index.is_file(), "Run suite before integration tests")
        for row in read_csv(index):
            with self.subTest(instance=row["instance_id"]):
                self.assertTrue(validate_instance(index.parent / row["instance_id"])["valid"])

    def test_reproducibility_and_corruption_detection(self):
        with tempfile.TemporaryDirectory() as temp:
            first, second = Path(temp) / "a" / "case", Path(temp) / "b" / "case"
            create_instance("data/processed", first, 42, 10, 2, "narrow")
            create_instance("data/processed", second, 42, 10, 2, "narrow")
            for path in first.iterdir():
                self.assertEqual(digest(path), digest(second / path.name), path.name)
            jobs = read_csv(second / "jobs.csv")
            jobs[0]["branch_id"] = "not_a_branch"
            write_csv(second / "jobs.csv", jobs)
            with self.assertRaisesRegex(ValueError, "checksum"):
                validate_instance(second)

    def test_paired_cases_hold_jobs_and_durations_constant(self):
        root = Path("data/instances")
        small = read_csv(root / "s42_j10_k1_narrow/jobs.csv")
        wide = read_csv(root / "s42_j10_k2_wide/jobs.csv")
        large = read_csv(root / "s42_j30_k1_narrow/jobs.csv")
        self.assertEqual(small, large[:10])
        for a, b in zip(small, wide):
            self.assertEqual({k: v for k, v in a.items() if k not in {"release_week", "deadline_week"}},
                             {k: v for k, v in b.items() if k not in {"release_week", "deadline_week"}})
            self.assertLessEqual(int(b["release_week"]), int(a["release_week"]))
            self.assertGreaterEqual(int(b["deadline_week"]), int(a["deadline_week"]))

    def test_source_load_conservation_and_capacity_bounds(self):
        from rts_maintenance.power import Dispatch
        d = Dispatch()
        source = read_csv("data/raw/RTS_Data/timeseries_data_files/Load/DAY_AHEAD_regional_Load.csv")
        for area in (1, 2, 3):
            indices = [i for i, b in enumerate(d.buses) if int(b["area"]) == area]
            original = np.array([float(r[str(area)]) for r in source[:8736]])
            np.testing.assert_allclose(d.demand[:, indices].sum(axis=1), original, atol=1e-7, rtol=1e-12)
        self.assertTrue((d.capacity >= 0).all())
        self.assertTrue((d.capacity <= np.array([float(g["nameplate_mw"]) for g in d.generators]) + 1e-8).all())

    def test_dispatch_cannot_create_energy_without_generation(self):
        from rts_maintenance.power import Dispatch
        d = Dispatch()
        d.capacity[:] = 0
        result = d.solve(0)
        total_load = float(d.demand[0].sum())
        self.assertAlmostEqual(result["shed_mw"], total_load, places=5)
        self.assertAlmostEqual(result["objective_usd_per_hour"], total_load * 10000, places=3)

    def test_ac_dc_limits_and_open_branch_zero_flow_are_audited(self):
        from rts_maintenance.power import Dispatch
        dispatch = Dispatch()
        result = dispatch.solve(0, ["A32-1", "A32-2"], allow_shedding=False)
        self.assertLessEqual(result["max_ac_flow_limit_violation_mw"], 1e-5)
        self.assertLessEqual(result["max_dc_flow_limit_violation_mw"], 1e-5)
        self.assertLessEqual(result["max_outaged_branch_flow_mw"], 1e-8)
        self.assertLessEqual(result["max_ac_loading_ratio"], 1 + 1e-8)
        self.assertLessEqual(result["max_dc_loading_ratio"], 1 + 1e-8)

    def test_multiweek_start_cost_uses_every_occupied_week(self):
        root = Path("data/screening/core10")
        if not root.is_dir():
            self.skipTest("Run screen for coefficient integration test")
        jobs = {j["job_id"]: j for j in read_csv("data/instances/s42_j10_k2_narrow/jobs.csv")}
        weekly = {(r["branch_id"], int(r["week"])): float(r["incremental_cost_usd"])
                  for r in read_csv(root / "single_outage_weekly.csv")}
        for row in read_csv(root / "separable_start_costs.csv"):
            j, start = jobs[row["job_id"]], int(row["start_week"])
            expected = sum(weekly[(j["branch_id"], t)] for t in range(start, start + int(j["duration_weeks"])))
            self.assertAlmostEqual(float(row["incremental_cost_usd"]), expected, places=6)

    def test_opl_export_preserves_dimensions_and_hour_vectors(self):
        path = Path("data/opl/core10.dat")
        if not path.is_file():
            self.skipTest("Run export-opl for export integration test")
        values = {}
        for line in path.read_text().splitlines():
            if line.startswith("//") or not line:
                continue
            key, value = line.split(" = ", 1)
            values[key] = json.loads(value[:-1])
        self.assertEqual((values["nJobs"], values["nBuses"], values["nHours"]), (10, 73, 156))
        self.assertEqual(sum(values["hourWeight"]), 8736)
        self.assertEqual(len(values["generatorCapacity"]), 158)
        self.assertTrue(all(len(row) == 156 for row in values["generatorCapacity"]))
        self.assertTrue(all(1 <= index <= 120 for index in values["jobBranch"]))
        self.assertEqual(sum(sum(row) for row in values["allowedStart"]), 46)
        from rts_maintenance.power import Dispatch
        d = Dispatch()
        hours = [int(r["hour_index"]) for r in d.reps]
        np.testing.assert_array_equal(values["demand"], d.demand[hours].T)
        np.testing.assert_array_equal(values["generatorCapacity"], d.capacity[hours].T)


if __name__ == "__main__":
    unittest.main()
