"""Sampling invariants and exact geometric edge cases for daily workloads."""
import tempfile
import unittest
from pathlib import Path

import numpy as np

from rts_maintenance.experiments import experiment_grid, geometric_durations, sample_jobs, generate_daily
from rts_maintenance.io import digest, read_csv


class ExperimentTests(unittest.TestCase):
    @staticmethod
    def branches():
        return [{"branch_id": f"L{k}", "from_area": k % 3 + 1} for k in range(120)]

    def test_geometric_distribution_edge_cases_and_mean(self):
        np.testing.assert_array_equal(geometric_durations([0, 0.49, 0.5, 0.99], 2), [1, 1, 2, 7])
        np.testing.assert_array_equal(geometric_durations([0, 0.99], 1), [1, 1])
        quantiles = (np.arange(100000) + 0.5) / 100000
        self.assertAlmostEqual(float(geometric_durations(quantiles, 30).mean()), 30, delta=0.01)
        self.assertGreater(int(geometric_durations([0.99999], 30)[0]), 90)
        with self.assertRaises(ValueError):
            geometric_durations([0.2], 0.5)

    def test_job_count_prefixes_and_common_parameter_draws(self):
        a = sample_jobs(self.branches(), 10, 9, 30, 42)
        b = sample_jobs(self.branches(), 20, 9, 30, 42)
        self.assertEqual(a, b[:10])
        self.assertEqual(len({j["branch_id"] for j in b}), 20)
        for before, after in zip(b, sample_jobs(self.branches(), 20, 30, 45, 42)):
            self.assertEqual(before["branch_id"], after["branch_id"])
            self.assertLessEqual(before["duration_days"], after["duration_days"])
            self.assertLessEqual(before["seasonal"], after["seasonal"])

    def test_individual_90_day_windows_and_no_duration_resampling(self):
        jobs = sample_jobs(self.branches(), 20, 30, 100, 42)
        for j in jobs:
            self.assertEqual(j["deadline_day"] - j["release_day"] + 1, 90)
            self.assertGreaterEqual(j["release_day"], 1)
            self.assertLessEqual(j["deadline_day"], 364)
            self.assertEqual(j["mandatory"], 1)
        self.assertGreater(len({j["release_day"] for j in jobs}), 1)
        # An oversized duration is a genuine infeasible sample, not resampled.
        long_jobs = sample_jobs(self.branches(), 20, 1000, 100, 42)
        self.assertTrue(any(j["duration_days"] > 90 and not j["duration_fits_window"] for j in long_jobs))
        for j in sample_jobs(self.branches(), 20, 9, 0, 42):
            self.assertEqual((j["release_day"], j["deadline_day"]), (1, 364))

    def test_grid_has_660_cells_and_no_sd_factor(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "grid.csv"
            report = experiment_grid(output=path)
            rows = read_csv(path)
            self.assertEqual(report["parameter_cells"], 660)
            self.assertFalse(report["simulation_executed"])
            self.assertEqual(len({(r["n_jobs"], r["mean_duration_days"], r["seasonal_percent"]) for r in rows}), 660)

    @unittest.skipUnless(Path("data/processed/manifest.json").is_file(), "Run fetch and prepare")
    def test_daily_artifact_is_deterministic_and_reports_its_units(self):
        with tempfile.TemporaryDirectory() as temp:
            a, b = Path(temp) / "a", Path(temp) / "b"
            first = generate_daily(a)
            second = generate_daily(b)
            self.assertEqual(first, second)
            self.assertEqual(digest(a / "instance.json"), digest(b / "instance.json"))
            self.assertEqual(first["schema_version"], "daily_geometric_v1")
            self.assertEqual(first["network_feasibility"], "not_solved")
            self.assertEqual(first["contingency_exceptions"], ["B11", "C11", "B12-1", "B13-2"])
            from rts_maintenance.synthesize import validate_instance
            with self.assertRaisesRegex(ValueError, "daily scheduling model"):
                validate_instance(a)


if __name__ == "__main__":
    unittest.main()
