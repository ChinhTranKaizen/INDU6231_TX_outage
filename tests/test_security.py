"""Analytical examples, independent contingency replay and scheduling certificates."""
import tempfile
import unittest
from pathlib import Path

import numpy as np
from scipy.optimize import linprog

from rts_maintenance.io import digest, write_csv, write_json, write_npz
from rts_maintenance.power import Dispatch
from rts_maintenance.security import SecurityDispatch


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        # Triangle plus a radial bus with local generation. At N-1, imports to
        # bus 2 are capped at 80 MW and radial bus 3 must serve itself.
        write_csv(self.root / "buses.csv", [{"bus_id": str(i)} for i in range(4)])
        write_csv(self.root / "branches.csv", [{"branch_id": name, "from_index": f,
            "to_index": t, "b_mw_per_rad": 100, "rating_mw": rating}
            for name, f, t, rating in [("a", 0, 1, 80), ("b", 1, 2, 80),
                                       ("c", 0, 2, 80), ("bridge", 0, 3, 50)]])
        write_csv(self.root / "generators.csv", [{"bus_index": b, "marginal_cost_usd_per_mwh": c}
            for b, c in [(0, 0), (2, 10), (3, 2)]])
        write_csv(self.root / "dc_links.csv", [], ["from_index", "to_index", "capacity_mw"])
        write_csv(self.root / "representative_hours.csv", [{"hour_index": 0, "week": 1, "weight_hours": 1}])
        write_npz(self.root / "hourly_arrays.npz", demand_mw=[[0, 0, 100, 10]],
                  capacity_mw=[[200, 100, 10]], net_load_mw=[110])
        write_json(self.root / "manifest.json", {"voll_usd_per_mwh": 10000,
            "files": {p.name: digest(p) for p in self.root.iterdir()}})

    def tearDown(self):
        self.temp.cleanup()

    def test_preventive_optimum_and_independent_all_contingency_replay(self):
        d = SecurityDispatch(self.root)
        base = Dispatch(self.root).solve(0, allow_shedding=False)
        secure = d.solve(0, return_state=True)
        self.assertAlmostEqual(base["objective_usd_per_hour"], 0)
        self.assertAlmostEqual(secure["objective_usd_per_hour"], 220)
        self.assertEqual(secure["security_audit"]["contingencies_checked"], 4)
        self.assertEqual(secure["security_audit"]["islanding_contingencies_checked"], 1)
        self.assertLessEqual(secure["security_audit"]["max_post_contingency_overload_mw"], 1e-6)
        for col, k in enumerate(d.topology(())["active"]):
            outages = [d.ids[k]]
            matrix = d.matrix(outages)
            bounds = d.bounds(0, outages, False)
            # Fix shared dispatch. Each scenario independently solves its actual
            # nodal/angle equations, using no LODF expressions.
            for g in range(d.ng):
                bounds[g] = (secure["state"][g], secure["state"][g])
            rhs = np.r_[d.demand[0], np.zeros(matrix.shape[0] - d.nn)]
            r = linprog(np.zeros(d.nvars), A_eq=matrix, b_eq=rhs, bounds=bounds, method="highs")
            self.assertTrue(r.success, r.message)
            np.testing.assert_allclose(r.x[d.flow_offset:d.dc_offset],
                secure["post_contingency_ac_flows_mw"][:, col], atol=1e-7)

    def test_lodfs_recomputed_after_planned_outage_and_existing_islands(self):
        d = SecurityDispatch(self.root)
        after_maintenance = d.solve(0, ["c"])
        self.assertAlmostEqual(after_maintenance["objective_usd_per_hour"], 1020)
        self.assertEqual(after_maintenance["security_audit"]["islanding_contingencies_checked"], 3)
        islanded = d.solve(0, ["bridge"])
        self.assertAlmostEqual(islanded["objective_usd_per_hour"], 220)
        self.assertEqual(islanded["security_audit"]["base_ac_components"], 2)

    def test_unsupplied_island_is_infeasible_and_has_capacity_certificate(self):
        d = SecurityDispatch(self.root)
        d.capacity[0, 2] = 0
        with self.assertRaisesRegex(RuntimeError, "infeasible"):
            d.solve(0)
        witness = d.island_supply_witnesses(0)
        self.assertEqual(len(witness), 1)
        self.assertEqual(witness[0]["contingency_branch"], "bridge")
        self.assertAlmostEqual(witness[0]["unavoidable_supply_deficit_mw"], 10)
        with self.assertRaisesRegex(ValueError, "zero shedding"):
            d.solve(0, allow_shedding=True)

    @unittest.skipUnless(Path("data/processed/manifest.json").is_file(), "Run fetch and prepare")
    def test_rts_contingency_flows_match_independent_dc_equations(self):
        d = SecurityDispatch()
        for planned in [(), ("A32-1",)]:
            secure = d.solve(0, planned, return_state=True)
            active = d.topology(planned)["active"]
            for col, local_k in enumerate(d.topology(planned)["contingencies"]):
                k = active[local_k]
                outages = set(planned) | {d.ids[k]}
                matrix = d.matrix(outages)
                bounds = d.bounds(0, outages, False)
                for index in list(range(d.ng)) + list(range(d.dc_offset, d.angle_offset)):
                    bounds[index] = (secure["state"][index], secure["state"][index])
                rhs = np.r_[d.demand[0], np.zeros(matrix.shape[0] - d.nn)]
                result = linprog(np.zeros(d.nvars), A_eq=matrix, b_eq=rhs,
                                 bounds=bounds, method="highs")
                self.assertTrue(result.success, result.message)
                predicted = np.zeros(d.nl)
                predicted[active] = secure["post_contingency_ac_flows_mw"][:, col]
                np.testing.assert_allclose(result.x[d.flow_offset:d.dc_offset], predicted, atol=1e-6)

    @unittest.skipUnless(Path("data/processed/manifest.json").is_file(), "Run fetch and prepare")
    def test_fixed_week_security_failure_proves_calendar_infeasibility(self):
        from rts_maintenance.configuration import ConfigurationModel
        model = ConfigurationModel(n_minus_one=True, strict_contingencies=True)
        report, starts = model.solve(time_limit=10)
        self.assertEqual(report["status"], 2)
        self.assertIsNone(starts)
        self.assertEqual({r["hour_index"] for r in model.fixed_week_security_failures}, {4866, 4985, 5414})

    def test_exception_changes_contingency_scope_but_keeps_planned_outage_physics(self):
        d = SecurityDispatch(self.root, contingency_exceptions=["bridge"])
        d.capacity[0, 2] = 0
        secure = d.solve(0, return_state=True)
        self.assertEqual(secure["security_audit"]["contingencies_checked"], 3)
        self.assertNotIn("bridge", secure["contingency_branches"])
        self.assertAlmostEqual(secure["state"][d.flow_offset + 3], 10)
        with self.assertRaisesRegex(RuntimeError, "infeasible"):
            d.solve(0, ["bridge"])
        # Excluding the failure does not waive the branch's normal rating.
        d.branches[3]["rating_mw"] = 5
        d.ratings[3] = 5
        with self.assertRaisesRegex(RuntimeError, "infeasible"):
            d.solve(0)

    @unittest.skipUnless(Path("data/processed/manifest.json").is_file(), "Run fetch and prepare")
    def test_named_exceptions_resolve_peak_baseline_failure(self):
        d = SecurityDispatch()
        secure = d.solve(5726)
        self.assertEqual(secure["security_audit"]["contingencies_checked"], 116)
        self.assertEqual(secure["security_audit"]["contingency_exceptions"], ["B11", "B12-1", "B13-2", "C11"])
        self.assertEqual(set(secure["security_audit"]["contingency_exception_reasons"]),
                         {"B11", "B12-1", "B13-2", "C11"})
        self.assertLessEqual(secure["security_audit"]["max_post_contingency_overload_mw"], 1e-6)
        with self.assertRaisesRegex(RuntimeError, "infeasible"):
            SecurityDispatch(contingency_exceptions=()).solve(5726)
        with self.assertRaisesRegex(RuntimeError, "infeasible"):
            d.solve(5726, ["B11"])

    @unittest.skipUnless(Path("data/processed/manifest.json").is_file(), "Run fetch and prepare")
    def test_pocket_exceptions_resolve_207_208_cut_but_keep_planned_outage_limits(self):
        # Hour 4839 is the 296 MW peak of the 207/208 pocket.
        d = SecurityDispatch()
        self.assertLessEqual(d.solve(4839)["security_audit"]["max_post_contingency_overload_mw"], 1e-6)
        with self.assertRaisesRegex(RuntimeError, "infeasible"):
            SecurityDispatch(contingency_exceptions=["B11", "C11"]).solve(4839)
        # Maintaining either pocket line still fails: one 175 MW line cannot carry 186 MW.
        for planned in ("B12-1", "B13-2"):
            with self.assertRaisesRegex(RuntimeError, "infeasible"):
                d.solve(4839, [planned])


if __name__ == "__main__":
    unittest.main()
