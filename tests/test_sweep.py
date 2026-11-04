"""Independently check the security proof and sweep accounting."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from rts_maintenance.daily import DailyClassifier
from rts_maintenance.io import read_csv
from rts_maintenance.security import SecurityDispatch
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
        # With B12-1/B13-2 excepted, the cut no longer proves infeasibility.
        settings = json.loads(Path("configs/feasibility_study.json").read_text())
        dispatch = SecurityDispatch(contingency_exceptions=settings["contingency_exceptions"])
        certificate = capacity_cut_certificate(dispatch)
        self.assertFalse(certificate["proves_all_maintenance_calendars_infeasible"])
        self.assertEqual(certificate["maximum_secure_import_capacity_over_all_patterns_mw"], 350)


class StubDispatch:
    """Day-level oracle: (day, outage set) pairs listed in `bad` are infeasible."""
    def __init__(self, days, bad):
        self.demand, self.bad, self.lp_solves = np.ones((24 * days, 1)), bad, 0

    def solve(self, hour, outages):
        self.lp_solves += 1
        if (hour // 24 + 1, frozenset(outages)) in self.bad:
            raise RuntimeError("LP is infeasible")


def job(branch, release, deadline, duration, area=1):
    return {"branch_id": branch, "release_day": release, "deadline_day": deadline, "duration_days": duration,
            "crew_area": area, "duration_fits_window": int(duration <= deadline - release + 1)}


class DailyClassifierTest(unittest.TestCase):
    def classify(self, jobs, bad_pairs, single_bad=None, days=3, crews=2):
        table = {"infeasible_hours": {"": [], "A": [], "B": [], **(single_bad or {})}}
        return DailyClassifier(StubDispatch(days, bad_pairs), table, days, crews, 60).classify(jobs)

    def test_cut_steers_overlap_off_a_bad_day(self):
        # Two 2-day jobs in a 3-day window overlap on day 2 or on days {1, 2} / {2, 3}.
        r = self.classify([job("A", 1, 3, 2), job("B", 1, 3, 2)], {(1, frozenset("AB"))})
        self.assertEqual(r["status"], "feasible")
        self.assertNotEqual(r["starts"], [1, 1])

    def test_unavoidable_bad_overlap_is_proven_infeasible(self):
        r = self.classify([job("A", 1, 3, 2), job("B", 1, 3, 2)], {(2, frozenset("AB"))})
        self.assertEqual((r["status"], r["reason"]), ("infeasible", "network_cuts_exclude_every_calendar"))

    def test_no_monotonicity_assumed(self):
        # A alone fails on day 1, but A with B passes: both must start on day 1.
        r = self.classify([job("A", 1, 1, 1), job("B", 1, 3, 1)], set(), single_bad={"A": [0]})
        self.assertEqual((r["status"], r["starts"]), ("feasible", [1, 1]))

    def test_crews_and_windows(self):
        r = self.classify([job("A", 1, 1, 1), job("B", 1, 1, 1)], set(), crews=1)
        self.assertEqual((r["status"], r["reason"]), ("infeasible", "no_calendar_meets_windows_and_crews"))
        r = self.classify([job("A", 1, 2, 3)], set())
        self.assertEqual((r["status"], r["reason"]), ("infeasible", "duration_exceeds_window"))

if __name__ == "__main__":
    unittest.main()
