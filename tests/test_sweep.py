"""Independently check the security proof and sweep accounting."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from rts_maintenance.io import read_csv
from rts_maintenance.sweep import capacity_cut_certificate, run_sweep

HISTORICAL_CONFIG = "configs/feasibility_study_b11_c11.json"


class SweepTests(unittest.TestCase):
    def network(self, exceptions=()):
        return SimpleNamespace(buses=[{"bus_id": "a", "bus_index": "0"}, {"bus_id": "b", "bus_index": "1"}],
            branches=[{"branch_id": name, "from_index": "0", "to_index": "1", "rating_mw": "50"}
                      for name in ("x", "y")], dc=[],
            generators=[{"bus_index": "0"}], capacity=np.full((24, 1), 10.0),
            demand=np.tile([[75.0, 0.0]], (24, 1)), contingency_exceptions=set(exceptions))

    def test_cut_bound_covers_every_boundary_maintenance_pattern(self):
        certificate = capacity_cut_certificate(self.network(), bus_ids=("a",), horizon_days=1)
        self.assertTrue(certificate["proves_all_maintenance_calendars_infeasible"])
        self.assertEqual(len(certificate["boundary_maintenance_patterns"]), 4)
        self.assertEqual(certificate["maximum_secure_import_capacity_over_all_patterns_mw"], 50)
        self.assertEqual(certificate["witness_shortfall_mw"], 15)
        self.assertEqual(certificate["relaxed_supply_lp_status"], 2)

    def test_cut_is_not_claimed_when_its_contingencies_are_excluded(self):
        certificate = capacity_cut_certificate(self.network(("x", "y")), bus_ids=("a",), horizon_days=1)
        self.assertFalse(certificate["proves_all_maintenance_calendars_infeasible"])
        self.assertEqual(certificate["maximum_secure_import_capacity_over_all_patterns_mw"], 100)
        self.assertEqual(certificate["relaxed_supply_lp_status"], 0)

    @unittest.skipUnless(Path("data/processed/manifest.json").is_file(), "Run fetch and prepare")
    def test_pilot_has_real_draws_reproducible_hashes_and_no_false_milp_claim(self):
        with tempfile.TemporaryDirectory() as temp:
            a, b = Path(temp) / "a", Path(temp) / "b"
            first = run_sweep(HISTORICAL_CONFIG, output=a, repetitions=2, pilot=True)
            second = run_sweep(HISTORICAL_CONFIG, output=b, repetitions=2, pilot=True)
            self.assertEqual(first["sampled_workloads"], 6)
            self.assertEqual(first["infeasible"], 6)
            self.assertEqual(first["unresolved"], 0)
            self.assertEqual(first["full_network_scheduling_milp_solves"], 0)
            self.assertEqual(first["cells_csv_sha256"], second["cells_csv_sha256"])
            for row in read_csv(a / "cells.csv"):
                self.assertEqual(len(row["window_failure_mask_by_repetition"]), 2)
                self.assertEqual(len(row["sampled_jobs_stream_sha256"]), 64)

    @unittest.skipUnless(Path("data/processed/manifest.json").is_file(), "Run fetch and prepare")
    def test_pocket_exceptions_remove_the_universal_certificate(self):
        # With B12-1/B13-2 excepted, the cut no longer proves infeasibility, and
        # the runner must refuse rather than report unsupported classifications.
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, "certificate unavailable"):
                run_sweep(output=Path(temp) / "s", repetitions=1, pilot=True)


if __name__ == "__main__":
    unittest.main()
