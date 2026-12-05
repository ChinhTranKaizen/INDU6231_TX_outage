"""Preventive DC N-1 dispatch, with topology-specific LODFs and bridge balance.

One dispatch (including HVDC setpoints) serves the base and every AC-branch
included contingency. Constraint generation checks every monitored branch under
every included contingency. B11, C11, B12-1 and B13-2 are explicit
project-scope exceptions; CONTINGENCY_EXCEPTION_REASONS records why.
"""
import csv
from collections import OrderedDict
from pathlib import Path
import time

import numpy as np
from scipy.linalg import solve
from scipy.optimize import linprog
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .power import Dispatch
from .io import digest, read_csv, write_json

# Default exclusions from the ADDITIONAL contingency set only (the four-exception policy).
# Each branch keeps its normal rating and planned-outage feasibility checks.
CONTINGENCY_EXCEPTION_REASONS = {
    "B11": ("Sole AC connection to bus 207 (207-208). Its loss islands bus 207, whose two 55 MW CTs "
            "(110 MW) cannot serve up to 125 MW of load; 162 baseline hours fail without this exception."),
    "C11": ("Sole AC connection to bus 307 (307-308). Its loss islands bus 307, whose two 55 MW CTs "
            "(110 MW) cannot serve up to 125 MW of load; 39 baseline hours fail without this exception."),
    "B12-1": ("One of two 175 MW lines (208-209) feeding the 207/208 load pocket. Its loss leaves 175 MW "
              "of import plus 110 MW of local CTs against up to 296 MW of demand; 20 summer peak hours "
              "fail by up to 11 MW without this exception."),
    "B13-2": ("One of two 175 MW lines (208-210) feeding the 207/208 load pocket. Its loss leaves 175 MW "
              "of import plus 110 MW of local CTs against up to 296 MW of demand; 20 summer peak hours "
              "fail by up to 11 MW without this exception."),
}
DEFAULT_CONTINGENCY_EXCEPTIONS = tuple(CONTINGENCY_EXCEPTION_REASONS)
# Results under the four-exception default policy. The B11/C11-only policy lives in
# results/n_minus_one_exceptions and the strict policy in results/n_minus_one.
DEFAULT_SECURE_OUTPUT = "results/n_minus_one_pocket_exceptions"


def exception_reasons(names):
    return {name: CONTINGENCY_EXCEPTION_REASONS.get(name, "Caller-supplied exception without a recorded reason")
            for name in sorted(names)}


class SecurityDispatch(Dispatch):
    def __init__(self, processed="data/processed", cache_size=128, contingency_exceptions=None,
                 post_contingency_rating="continuous", raw="data/raw"):
        super().__init__(processed)
        self.cache_size = cache_size
        self.lp_solves = 0
        self.topologies = OrderedDict()
        self.ids = [b["branch_id"] for b in self.branches]
        exceptions = (set(DEFAULT_CONTINGENCY_EXCEPTIONS) & set(self.ids)
                      if contingency_exceptions is None else set(contingency_exceptions))
        if not exceptions <= set(self.ids):
            raise ValueError("Unknown contingency exception branch")
        self.contingency_exceptions = frozenset(exceptions)
        # Base-case flows always use the continuous rating (Dispatch.bounds).
        # self.ratings is the post-contingency limit only: continuous, or the
        # source long-term emergency (LTE) rating.
        self.post_contingency_rating = post_contingency_rating
        if post_contingency_rating == "continuous":
            self.ratings = np.array([float(b["rating_mw"]) for b in self.branches])
        elif post_contingency_rating == "lte":
            with open(Path(raw) / "RTS_Data/SourceData/branch.csv") as handle:
                lte = {r["UID"]: float(r["LTE Rating"]) for r in csv.DictReader(handle)}
            self.ratings = np.array([lte[i] for i in self.ids])
        else:
            raise ValueError("post_contingency_rating must be 'continuous' or 'lte'")
        self.incidence = np.zeros((self.nl, self.nn))
        for k, b in enumerate(self.branches):
            self.incidence[k, int(b["from_index"])] = 1
            self.incidence[k, int(b["to_index"])] = -1
        self.susceptance = np.array([float(b["b_mw_per_rad"]) for b in self.branches])

    def topology(self, outages):
        key = frozenset(outages)
        if key in self.topologies:
            self.topologies.move_to_end(key)
            return self.topologies[key]
        if not key <= set(self.ids):
            raise ValueError("Unknown outage branch")
        active = np.array([k for k, name in enumerate(self.ids) if name not in key], dtype=int)
        a = self.incidence[active]
        adjacency = np.abs(a).T @ np.abs(a)
        ncomp, labels = connected_components(coo_matrix(adjacency), directed=False)
        # Ground one bus in EACH AC component; HVDC does not impose AC angles.
        grounded = {int(np.flatnonzero(labels == c)[0]) for c in range(ncomp)}
        keep = [n for n in range(self.nn) if n not in grounded]
        reduced = a[:, keep]
        laplacian = reduced.T @ (self.susceptance[active, None] * reduced)
        endpoint_ptdf = (self.susceptance[active, None] * reduced) @ solve(
            laplacian, reduced.T, assume_a="pos")
        # Detect bridges combinatorially: never divide by a nearly-zero LODF
        # denominator for an islanding contingency or silently omit that outage.
        bridges, ordinary = [], []
        for col, k in enumerate(active):
            other = np.delete(a, col, axis=0)
            count = connected_components(coo_matrix(np.abs(other).T @ np.abs(other)), directed=False)[0]
            (bridges if count > ncomp else ordinary).append(col)
        lodf = np.zeros_like(endpoint_ptdf)
        for col in ordinary:
            denominator = 1 - endpoint_ptdf[col, col]
            if abs(denominator) < 1e-10:
                raise RuntimeError("Ill-conditioned non-islanding contingency")
            lodf[:, col] = endpoint_ptdf[:, col] / denominator
            lodf[col, col] = -1
        contingencies = [c for c, k in enumerate(active) if self.ids[k] not in self.contingency_exceptions]
        checked_bridges = [c for c in bridges if c in contingencies]
        item = {"active": active, "lodf": lodf, "bridges": bridges,
                "contingencies": contingencies, "checked_bridges": checked_bridges,
                "ordinary": ordinary, "cuts": set(), "base_components": ncomp}
        self.topologies[key] = item
        while len(self.topologies) > self.cache_size:
            old, _ = self.topologies.popitem(last=False)
            self._matrices.pop(old, None)
        return item

    def cut_matrix(self, topology):
        active, lodf = topology["active"], topology["lodf"]
        rows, cols, values, limits = [], [], [], []
        for row, (i, k, sign) in enumerate(sorted(topology["cuts"])):
            rows.extend((row, row))
            cols.extend((self.flow_offset + int(active[i]), self.flow_offset + int(active[k])))
            values.extend((sign, sign * lodf[i, k]))
            limits.append(self.ratings[active[i]])
        return coo_matrix((values, (rows, cols)), shape=(len(limits), self.nvars)).tocsr(), np.array(limits)

    def solve(self, hour, outages=(), allow_shedding=False, return_state=False):
        if allow_shedding:
            raise ValueError("Preventive N-1 mode requires hard zero shedding")
        if not 0 <= hour < len(self.demand):
            raise ValueError("Hour index outside modeled horizon")
        outages = frozenset(outages)
        top = self.topology(outages)
        active, lodf = top["active"], top["lodf"]
        contingencies = top["contingencies"]
        matrix = self.matrix(outages)
        rhs = np.r_[self.demand[hour], np.zeros(matrix.shape[0] - self.nn)]
        bounds = self.bounds(hour, outages, False)
        # Loss of a bridge is survivable at fixed injections iff its pre-outage
        # flow is zero. The remaining base flows then satisfy each island's KCL.
        for col in top["checked_bridges"]:
            bounds[self.flow_offset + int(active[col])] = (0, 0)
        iterations = 0
        while True:
            aub, bub = self.cut_matrix(top)
            # HiGHS can stop on a numerical solve error (status 4); retry with
            # interior point, then dual simplex, before reporting a failure.
            for method in ("highs", "highs-ipm", "highs-ds"):
                result = linprog(self.objective, A_eq=matrix, b_eq=rhs,
                                 A_ub=aub if len(bub) else None,
                                 b_ub=bub if len(bub) else None, bounds=bounds, method=method)
                if result.status != 4:
                    break
            self.lp_solves += 1
            iterations += 1
            if not result.success:
                raise RuntimeError(f"N-1 dispatch LP failed at hour {hour}, planned outages {sorted(outages)}: {result.message}")
            f = result.x[self.flow_offset:self.dc_offset][active]
            post = f[:, None] + lodf[:, contingencies] * f[contingencies][None, :]
            # Bridge columns are represented separately by the zero-flow bound.
            # f remains valid on the other branches; the failed branch is zero.
            post[contingencies, np.arange(len(contingencies))] = 0
            violation = np.abs(post) - self.ratings[active, None]
            bad_i, bad_k = np.where(violation > 1e-6)
            if not len(bad_i):
                break
            cuts = {(int(i), int(contingencies[k]), 1 if post[i, k] > 0 else -1) for i, k in zip(bad_i, bad_k)}
            new = cuts - top["cuts"]
            if not new:
                raise RuntimeError("N-1 constraint generation stalled above tolerance")
            top["cuts"].update(new)
        summary = self.summarize(hour, outages, result, matrix, rhs)
        loading = np.abs(post) / self.ratings[active, None]
        i, k = np.unravel_index(loading.argmax(), loading.shape) if loading.size else (0, 0)
        summary["security_audit"] = {
            "mode": "preventive_ac_branch_n_minus_1", "contingencies_checked": len(contingencies),
            "contingency_exceptions": sorted(self.contingency_exceptions),
            "contingency_exception_reasons": exception_reasons(self.contingency_exceptions),
            "islanding_contingencies_checked": len(top["checked_bridges"]),
            "base_ac_components": top["base_components"],
            "max_post_contingency_overload_mw": float(np.maximum(violation, 0).max(initial=0)),
            "max_post_contingency_loading_ratio": float(loading.max(initial=0)),
            "max_bridge_flow_mw": float(np.abs(f[top["checked_bridges"]]).max(initial=0)),
            "worst_contingency_branch": self.ids[active[contingencies[k]]] if len(contingencies) else None,
            "worst_monitored_branch": self.ids[active[i]] if len(contingencies) else None,
            "constraint_generation_lp_solves": iterations,
            "generated_thermal_inequalities": len(top["cuts"]),
        }
        if return_state:
            summary["state"] = result.x
            summary["post_contingency_ac_flows_mw"] = post
            summary["contingency_branches"] = [self.ids[active[c]] for c in contingencies]
        return summary

    def island_supply_witnesses(self, hour, outages=()):
        """Necessary island-capacity inequalities, independent of LODF calculations."""
        top = self.topology(outages)
        witnesses = []
        for col in top["checked_bridges"]:
            failed = int(top["active"][col])
            other = np.delete(self.incidence[top["active"]], col, axis=0)
            count, labels = connected_components(coo_matrix(np.abs(other).T @ np.abs(other)), directed=False)
            for component in range(count):
                buses = set(np.flatnonzero(labels == component).tolist())
                demand = float(self.demand[hour, sorted(buses)].sum())
                supply = sum(float(self.capacity[hour, g]) for g, gen in enumerate(self.generators)
                             if int(gen["bus_index"]) in buses)
                imports = sum(float(link["capacity_mw"]) for link in self.dc
                              if (int(link["from_index"]) in buses) != (int(link["to_index"]) in buses))
                deficit = demand - supply - imports
                if deficit > 1e-6:
                    witnesses.append({"contingency_branch": self.ids[failed],
                        "island_buses": [self.buses[n]["bus_id"] for n in sorted(buses)],
                        "demand_mw": demand, "available_generation_mw": supply,
                        "maximum_hvdc_import_mw": imports,
                        "unavoidable_supply_deficit_mw": deficit})
        return witnesses


def resolve_exceptions(strict_contingencies=False, contingency_exceptions=None):
    """None means the default policy; strict means no exceptions."""
    if strict_contingencies and contingency_exceptions is not None:
        raise ValueError("Choose either strict contingencies or an explicit exception list")
    return () if strict_contingencies else contingency_exceptions


def audit_security(processed="data/processed", output=None, full_hours=False, strict_contingencies=False,
                   contingency_exceptions=None):
    """Check the intact network before interpreting a security-constrained schedule."""
    if output is None and contingency_exceptions is not None:
        raise ValueError("Pass --output for a non-default exception list so the default-policy results are not overwritten")
    name = "baseline_full_hour_audit.json" if full_hours else "baseline_audit.json"
    destination = output or f"{'results/n_minus_one' if strict_contingencies else DEFAULT_SECURE_OUTPUT}/{name}"
    started = time.perf_counter()
    d = SecurityDispatch(processed, contingency_exceptions=resolve_exceptions(strict_contingencies, contingency_exceptions))
    hours = read_csv(Path(processed) / "hours.csv")
    selected = range(len(d.demand)) if full_hours else [int(r["hour_index"]) for r in d.reps]
    failures, max_loading, checks, max_violation = [], 0.0, 0, 0.0
    for number, hour in enumerate(selected, 1):
        try:
            r = d.solve(hour)
            checks += r["security_audit"]["contingencies_checked"]
            max_loading = max(max_loading, r["security_audit"]["max_post_contingency_loading_ratio"])
            max_violation = max(max_violation, r["security_audit"]["max_post_contingency_overload_mw"])
        except RuntimeError as exc:
            if "infeasible" not in str(exc).lower():
                raise
            failures.append({"hour_index": hour, "week": hour // 168 + 1,
                "timestamp": hours[hour]["timestamp_start"], "reason": str(exc),
                "island_supply_witnesses": d.island_supply_witnesses(hour)})
        if number % 2000 == 0:
            print(f"N-1 baseline checked {number}/{len(selected)} hours", flush=True)
    report = {"mode": "preventive_ac_branch_n_minus_1", "planned_outages": [],
        "scope": "all_8736_hours" if full_hours else "156_representative_hours",
        "hours_checked": len(selected), "feasible_hours": len(selected) - len(failures),
        "infeasible_hours": len(failures), "security_feasible": not failures,
        "contingencies_per_hour": d.nl - len(d.contingency_exceptions),
        "contingency_exceptions": sorted(d.contingency_exceptions),
        "contingency_exception_reasons": exception_reasons(d.contingency_exceptions),
        "successfully_audited_hour_contingency_pairs": checks,
        "max_loading_ratio_on_feasible_hours": max_loading,
        "max_overload_mw_on_feasible_hours": max_violation,
        "failed_hours": failures, "elapsed_seconds": time.perf_counter() - started,
        "security_dispatch_lp_solves": d.lp_solves,
        "source_revision": d.manifest["source_revision"],
        "processed_manifest_sha256": digest(Path(processed) / "manifest.json"),
        "zero_shedding": True, "emergency_redispatch": False,
        "ratings": "source_continuous_ratings", "generator_and_hvdc_contingencies": False}
    write_json(destination, report)
    return report
