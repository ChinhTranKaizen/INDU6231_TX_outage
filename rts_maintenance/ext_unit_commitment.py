"""Weekly DC unit commitment (UC) pricing of outage configurations.

Every other model in the project prices an outage set with an hourly economic
dispatch LP: zero minimum output, no commitment, no ramping, so the 168 hours
of a week are independent. This module prices the same weekly outage set S with
a 168-hour DC unit commitment for the 73 RTS-GMLC thermal units:

* minimum stable output PMin, binary commitment u, start-up indicator v
  (tight Rajan-Takriti minimum up/down time inequalities),
* hourly ramp limits from ``Ramp Rate MW/Min`` (start-up/shut-down limit
  max(PMin, ramp)), written only for units whose hourly ramp is below PMax,
* start cost = warm-start heat (MMBTU) x fuel price + non-fuel start cost
  (cold-start heat for the nuclear unit, whose warm value is 0 in the source),
* the same linear energy cost as the hourly LP (full-load secant heat rate x
  fuel price + VOM, docs/data.md), the same curtailable renewables, HVDC limit,
  continuous branch ratings, zero shedding, and the outage set removed.

The week starts with a free commitment state (no start cost or minimum
up/down history at hour 0), identically for every configuration.

``python -m rts_maintenance.ext_unit_commitment`` reproduces
results/extensions/unit_commitment/.
"""
import argparse
import csv
import json
import math
import time
from pathlib import Path

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix
from scipy.stats import kendalltau, spearmanr

from .io import write_csv, write_json
from .power import Dispatch

THERMAL = {"CT", "CC", "STEAM", "NUCLEAR"}
HOURS = 168


class WeeklyUC:
    """168-hour DC unit commitment on one week of the RTS-GMLC year."""

    def __init__(self, processed="data/processed", raw="data/raw", dispatch=None):
        self.d = dispatch or Dispatch(processed)
        source = {r["GEN UID"]: r for r in csv.DictReader(open(Path(raw) / "RTS_Data/SourceData/gen.csv"))}
        self.thermal = [i for i, g in enumerate(self.d.generators) if g["unit_type"] in THERMAL]
        self.unit = []
        for i in self.thermal:
            g = source[self.d.generators[i]["generator_id"]]
            pmax, pmin = float(g["PMax MW"]), float(g["PMin MW"])
            if abs(pmax - float(self.d.generators[i]["nameplate_mw"])) > 1e-9:
                raise ValueError("gen.csv disagrees with processed nameplate")
            heat = float(g["Start Heat Warm MBTU"]) or float(g["Start Heat Cold MBTU"])
            ramp = 60.0 * float(g["Ramp Rate MW/Min"])
            self.unit.append({"gen": i, "id": g["GEN UID"], "type": g["Unit Type"], "pmax": pmax, "pmin": pmin,
                              "up": max(1, math.ceil(float(g["Min Up Time Hr"]))),
                              "down": max(1, math.ceil(float(g["Min Down Time Hr"]))),
                              "ramp": ramp, "startup_limit": max(pmin, ramp),
                              "start_cost": heat * float(g["Fuel Price $/MMBTU"]) + float(g["Non Fuel Start Cost $"])})
        self.nu = len(self.unit)
        ng, nl, nd, nn = self.d.ng, self.d.nl, self.d.nd, self.d.nn
        # Per-hour block: p[ng], f[nl], q[nd], theta[nn], u[nu], v[nu].
        self.o_f, self.o_q, self.o_th = ng, ng + nl, ng + nl + nd
        self.o_u = self.o_th + nn
        self.o_v = self.o_u + self.nu
        self.block = self.o_v + self.nu
        self.nvars = HOURS * self.block
        self._structure = None

    def col(self, hour, offset, index):
        return hour * self.block + offset + index

    def structure(self, relax_commitment_rules=False):
        """Sparse rows shared by every week and outage set (built once)."""
        key = relax_commitment_rules
        if self._structure is not None and self._structure[0] == key:
            return self._structure[1]
        d = self.d
        rows, cols, vals, lo, hi = [], [], [], [], []
        tags = []  # (kind, hour, index) for rows whose bounds depend on week/outages
        r = 0

        def row(entries, lower, upper, tag=None):
            nonlocal r
            for c, v in entries:
                rows.append(r)
                cols.append(c)
                vals.append(v)
            lo.append(lower)
            hi.append(upper)
            tags.append(tag)
            r += 1

        bus_gens = [[] for _ in range(d.nn)]
        for i, g in enumerate(d.generators):
            bus_gens[int(g["bus_index"])].append(i)
        bus_lines = [[] for _ in range(d.nn)]
        for i, b in enumerate(d.branches):
            bus_lines[int(b["from_index"])].append((i, -1))
            bus_lines[int(b["to_index"])].append((i, 1))
        bus_dc = [[] for _ in range(d.nn)]
        for i, b in enumerate(d.dc):
            bus_dc[int(b["from_index"])].append((i, -1))
            bus_dc[int(b["to_index"])].append((i, 1))
        for h in range(HOURS):
            for n in range(d.nn):
                e = [(self.col(h, 0, g), 1) for g in bus_gens[n]]
                e += [(self.col(h, self.o_f, i), s) for i, s in bus_lines[n]]
                e += [(self.col(h, self.o_q, i), s) for i, s in bus_dc[n]]
                row(e, 0, 0, ("balance", h, n))
            for i, b in enumerate(d.branches):
                coefficient = float(b["b_mw_per_rad"])
                row([(self.col(h, self.o_f, i), 1), (self.col(h, self.o_th, int(b["from_index"])), -coefficient),
                     (self.col(h, self.o_th, int(b["to_index"])), coefficient)], 0, 0, ("flow", h, i))
            row([(self.col(h, self.o_th, 0), 1)], 0, 0)
            for k, unit in enumerate(self.unit):
                p, u = self.col(h, 0, unit["gen"]), self.col(h, self.o_u, k)
                row([(p, 1), (u, -unit["pmax"])], -np.inf, 0)
                pmin = 0.0 if relax_commitment_rules else unit["pmin"]
                if pmin > 0:
                    row([(p, 1), (u, -pmin)], 0, np.inf)
                if relax_commitment_rules:
                    continue
                v = self.col(h, self.o_v, k)
                if h >= 1:
                    # v_h >= u_h - u_{h-1}
                    row([(v, 1), (u, -1), (self.col(h - 1, self.o_u, k), 1)], 0, np.inf)
                    first = max(1, h - unit["up"] + 1)
                    if unit["up"] >= 2:
                        row([(self.col(t, self.o_v, k), 1) for t in range(first, h + 1)] + [(u, -1)], -np.inf, 0)
                    first = max(1, h - unit["down"] + 1)
                    if unit["down"] >= 2:
                        # Shut-downs in (first..h) leave the unit off at h: sum v + u_{first-1} <= 1.
                        row([(self.col(t, self.o_v, k), 1) for t in range(first, h + 1)]
                            + [(self.col(first - 1, self.o_u, k), 1)], -np.inf, 1)
                    if unit["ramp"] < unit["pmax"]:
                        prev_p, prev_u = self.col(h - 1, 0, unit["gen"]), self.col(h - 1, self.o_u, k)
                        ru, su = unit["ramp"], unit["startup_limit"]
                        # p_h - p_{h-1} <= RU u_{h-1} + SU v_h
                        row([(p, 1), (prev_p, -1), (prev_u, -ru), (v, -su)], -np.inf, 0)
                        # p_{h-1} - p_h <= RD u_h + SD w_h, w_h = u_{h-1} - u_h + v_h
                        row([(prev_p, 1), (p, -1), (u, -ru + su), (prev_u, -su), (v, -su)], -np.inf, 0)
        matrix = coo_matrix((vals, (rows, cols)), shape=(r, self.nvars)).tocsr()
        result = {"matrix": matrix, "lower": np.array(lo, float), "upper": np.array(hi, float), "tags": tags}
        result["balance_rows"] = np.array([i for i, t in enumerate(tags) if t and t[0] == "balance"])
        result["flow_rows"] = {(t[1], t[2]): i for i, t in enumerate(tags) if t and t[0] == "flow"}
        self._structure = (key, result)
        return result

    def problem(self, week, outages=(), relax_commitment_rules=False):
        s = self.structure(relax_commitment_rules)
        d = self.d
        hours = np.arange((week - 1) * HOURS, week * HOURS)
        outages = set(outages)
        out_index = [i for i, b in enumerate(d.branches) if b["branch_id"] in outages]
        if len(out_index) != len(outages):
            raise ValueError("Unknown outage branch")
        lower, upper = s["lower"].copy(), s["upper"].copy()
        demand = d.demand[hours].reshape(-1)
        lower[s["balance_rows"]] = demand
        upper[s["balance_rows"]] = demand
        for h in range(HOURS):
            for i in out_index:
                k = s["flow_rows"][(h, i)]
                lower[k], upper[k] = -np.inf, np.inf  # Open branch: no flow law.
        lb, ub = np.zeros(self.nvars), np.zeros(self.nvars)
        cost = np.zeros(self.nvars)
        integrality = np.zeros(self.nvars, dtype=np.int32)
        ratings = np.array([float(b["rating_mw"]) for b in d.branches])
        ratings[out_index] = 0
        dc_caps = np.array([float(b["capacity_mw"]) for b in d.dc])
        thermal = np.zeros(d.ng, bool)
        thermal[self.thermal] = True
        for h, hour in enumerate(hours):
            base = h * self.block
            ub[base:base + d.ng] = d.capacity[hour]
            cost[base:base + d.ng] = d.costs
            lb[base + self.o_f:base + self.o_q] = -ratings
            ub[base + self.o_f:base + self.o_q] = ratings
            lb[base + self.o_q:base + self.o_th] = -dc_caps
            ub[base + self.o_q:base + self.o_th] = dc_caps
            lb[base + self.o_th:base + self.o_u] = -np.inf
            ub[base + self.o_th:base + self.o_u] = np.inf
            ub[base + self.o_u:base + self.o_v] = 1
            integrality[base + self.o_u:base + self.o_v] = 1
            if not relax_commitment_rules and h >= 1:
                ub[base + self.o_v:base + self.block] = 1
                cost[base + self.o_v:base + self.block] = [u["start_cost"] for u in self.unit]
            # Thermal p carries the commitment bound through rows; keep box at PMax.
        return {"c": cost, "matrix": s["matrix"], "row_lower": lower, "row_upper": upper,
                "lb": lb, "ub": ub, "integrality": integrality, "hours": hours}

    def solve(self, week, outages=(), mode="milp", mip_rel_gap=1e-4, time_limit=600,
              relax_commitment_rules=False, fixed_commitment=None):
        """mode: 'milp' (binary u), 'lp' (u in [0,1]), or 'held': the slow units (steam, CC, nuclear)
        keep u, v from fixed_commitment (a full commitment vector) while the combustion turbines
        re-commit with u in [0,1]."""
        prob = self.problem(week, outages, relax_commitment_rules)
        integrality = prob["integrality"] if mode == "milp" else np.zeros(self.nvars, dtype=np.int32)
        lb, ub = prob["lb"], prob["ub"]
        if mode == "held":
            lb, ub = lb.copy(), ub.copy()
            slow = [k for k, unit in enumerate(self.unit) if unit["type"] != "CT"]
            idx = self.commitment_columns(slow)
            lb[idx] = fixed_commitment[self.commitment_positions(slow)]
            ub[idx] = lb[idx]
        options = {"time_limit": time_limit, "presolve": True, "disp": False}
        if mode == "milp":
            options["mip_rel_gap"] = mip_rel_gap
        started = time.perf_counter()
        result = milp(prob["c"], constraints=LinearConstraint(prob["matrix"], prob["row_lower"], prob["row_upper"]),
                      integrality=integrality, bounds=Bounds(lb, ub), options=options)
        seconds = time.perf_counter() - started
        if result.x is None:
            raise RuntimeError(f"UC {mode} week {week} outages {sorted(outages)} infeasible or failed: {result.message}")
        x = result.x
        residual = prob["matrix"] @ x
        violation = float(max(np.max(prob["row_lower"] - residual, initial=0),
                              np.max(residual - prob["row_upper"], initial=0)))
        if violation > 1e-5:
            raise RuntimeError(f"UC row violation {violation}")
        p = x.reshape(HOURS, self.block)[:, :self.d.ng]
        u = x.reshape(HOURS, self.block)[:, self.o_u:self.o_v]
        v = x.reshape(HOURS, self.block)[:, self.o_v:]
        energy = float((p * self.d.costs).sum())
        bound = getattr(result, "mip_dual_bound", None)
        return {"week": week, "outages": sorted(outages), "mode": mode, "status": int(result.status),
                "message": result.message, "cost_usd": float(result.fun), "energy_cost_usd": energy,
                "start_cost_usd": float(result.fun) - energy,
                "dual_bound_usd": float(bound) if bound is not None and np.isfinite(bound) else float(result.fun),
                "mip_gap": float(getattr(result, "mip_gap", 0.0) or 0.0), "seconds": seconds,
                "starts": float(v.sum()), "committed_unit_hours": float(u.sum()),
                "fractional_u": int(((u > 1e-6) & (u < 1 - 1e-6)).sum()), "max_row_violation": violation,
                "commitment": x[self.commitment_columns()]}

    def commitment_columns(self, units=None):
        units = np.arange(self.nu) if units is None else np.asarray(units)
        h = np.arange(HOURS)[:, None] * self.block
        u = (h + self.o_u + units[None, :]).ravel()
        v = (h + self.o_v + units[None, :]).ravel()
        return np.r_[u, v]

    def commitment_positions(self, units):
        """Positions of `units` inside the full commitment vector returned by solve()."""
        units = np.asarray(units)
        h = np.arange(HOURS)[:, None] * self.nu
        u = (h + units[None, :]).ravel()
        return np.r_[u, HOURS * self.nu + u]


def topology_key(dispatch, branches):
    """Electrically identical outage sets (e.g. either circuit of a parallel pair) share one key."""
    lookup = {b["branch_id"]: b for b in dispatch.branches}
    return tuple(sorted((min(int(lookup[x]["from_index"]), int(lookup[x]["to_index"])),
                         max(int(lookup[x]["from_index"]), int(lookup[x]["to_index"])),
                         round(float(lookup[x]["b_mw_per_rad"]), 9), float(lookup[x]["rating_mw"]))
                        for x in branches))


def active_branches(model, calendar, week):
    return sorted(j["branch_id"] for j in model.jobs
                  if calendar[j["job_id"]] <= week < calendar[j["job_id"]] + j["duration_weeks"])


def run(instance="data/instances/s42_j10_k2_narrow", screening="data/screening/core10", weeks=None, n_weeks=3,
        output="results/extensions/unit_commitment", mip_rel_gap=1e-3, time_limit=240, smoke=False):
    from .configuration import ConfigurationModel
    started = time.perf_counter()
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    print("Pricing every configuration on all 8,736 hours (hourly LP)", flush=True)
    model = ConfigurationModel(instance, "data/processed", screening, full_hour_pricing=not smoke)
    lp_seconds = time.perf_counter() - started
    counts = {}
    for c in model.configurations:
        counts[c["week"]] = counts.get(c["week"], 0) + 1
    if weeks is None:
        weeks = sorted(sorted(counts, key=lambda t: (-counts[t], t))[:n_weeks])
    report, lp_starts = model.solve(time_limit=120)
    lp_eval = model.evaluate(lp_starts, full_hours=True)
    if not smoke and abs(lp_eval["incremental_cost_usd"] - report["incumbent_incremental_usd"]) > 0.05:
        raise RuntimeError("Full-hour configuration optimum disagrees with replay")
    print(f"Full-hour LP calendar {lp_starts}: {lp_eval['incremental_cost_usd']:.2f} USD", flush=True)
    uc = WeeklyUC(dispatch=model.d)
    rows, week_rows, solves, validation = [], [], [], []
    for week in weeks:
        configs = [c for c in model.configurations if c["week"] == week]
        keys = {}
        for c in configs:
            keys.setdefault(topology_key(model.d, c["branches"]), c["branches"])
        keys.setdefault((), [])
        # Intact-network UC MILP: calibration and the commitment held for slow units in the 'uc_held' bracket.
        intact = uc.solve(week, (), mode="milp", mip_rel_gap=mip_rel_gap, time_limit=time_limit)
        commitment = np.rint(intact["commitment"])
        recheck = uc.solve(week, (), mode="held", fixed_commitment=commitment)
        print(f"week {week} intact UC-MILP {intact['cost_usd']:.0f} bound {intact['dual_bound_usd']:.0f} "
              f"gap {intact['mip_gap']:.2e} {intact['seconds']:.0f}s; held recheck {recheck['cost_usd']:.0f}", flush=True)
        priced = {}
        for n, (key, branches) in enumerate(sorted(keys.items(), key=lambda kv: len(kv[0]))):
            hourly = sum(model.dispatch(h, branches)["objective_usd_per_hour"]
                         for h in range((week - 1) * HOURS, week * HOURS))
            result = {"hourly_lp_usd": hourly}
            relax = uc.solve(week, branches, mode="lp")
            result.update(uc_lp_usd=relax["cost_usd"], uc_lp_start_cost_usd=relax["start_cost_usd"],
                          uc_lp_seconds=relax["seconds"], uc_lp_fractional_u=relax["fractional_u"])
            try:
                fixed = uc.solve(week, branches, mode="held", fixed_commitment=commitment)
                result.update(uc_held_usd=fixed["cost_usd"], uc_held_seconds=fixed["seconds"], uc_held_error="")
            except RuntimeError as exc:
                result.update(uc_held_usd=None, uc_held_seconds=None, uc_held_error=str(exc)[:200])
            priced[key] = result
            solves.append(dict(week=week, outage_branches=" ".join(branches), **result))
            print(f"week {week} topology {n + 1}/{len(keys)} {branches}: LP {hourly:.0f} UC-LP {result['uc_lp_usd']:.0f} "
                  f"({result['uc_lp_seconds']:.0f}s) held {result['uc_held_usd']}", flush=True)
        # Check: with PMin = 0 and no commitment rules the weekly model must equal the 168 hourly LPs.
        checks = []
        for key in [(), max(keys, key=len)]:
            relaxed = uc.solve(week, keys[key], mode="lp", relax_commitment_rules=True)
            checks.append(abs(relaxed["cost_usd"] - priced[key]["hourly_lp_usd"]))
        validation.append({"week": week, "max_abs_difference_usd": max(checks)})
        if max(checks) > 1e-2:
            raise RuntimeError(f"Relaxed weekly model disagrees with hourly LPs by {max(checks)} USD")
        base = priced[()]
        if base["uc_held_usd"] is None or abs(base["uc_held_usd"] - recheck["cost_usd"]) > 1e-3 * abs(recheck["cost_usd"]):
            raise RuntimeError("Fixed-commitment intact cost does not reproduce")
        for c in configs:
            p = priced[topology_key(model.d, c["branches"])]
            row = {"week": week, "outage_branches": " ".join(sorted(c["branches"])),
                   "hourly_lp_increment_usd": p["hourly_lp_usd"] - base["hourly_lp_usd"],
                   "configuration_model_increment_usd": c["incremental_usd"],
                   "uc_lp_increment_usd": p["uc_lp_usd"] - base["uc_lp_usd"],
                   "uc_held_increment_usd": None if p["uc_held_usd"] is None else p["uc_held_usd"] - base["uc_held_usd"]}
            if not smoke and abs(row["hourly_lp_increment_usd"] - c["incremental_usd"]) > 0.05:
                raise RuntimeError("Own full-hour LP pricing disagrees with ConfigurationModel")
            rows.append(row)
        base = dict(base, uc_milp_usd=intact["cost_usd"], uc_milp_bound_usd=intact["dual_bound_usd"],
                    uc_milp_gap=intact["mip_gap"], uc_milp_seconds=intact["seconds"],
                    uc_milp_start_cost_usd=intact["start_cost_usd"], uc_milp_starts=intact["starts"],
                    uc_milp_message=intact["message"])
        week_rows.append({"week": week, "configurations": len(configs), "distinct_topologies": len(keys),
                          "intact": base})
        write_csv(out / "configuration_costs.csv", rows)
        write_csv(out / "topology_solves.csv", solves)
    summary = {"instance": instance, "weeks": weeks, "pricing": "all 168 hours of each studied week; USD",
               "time_basis": "RTS-GMLC source-local hours of 2020, no DST",
               "start_cost_basis": "warm-start heat x fuel price (cold for nuclear) + non-fuel start cost",
               "energy_cost_basis": "same linear full-load secant cost as the hourly LP",
               "initial_state": "free commitment at hour 0 of each week, identical for every configuration",
               "mip_rel_gap": mip_rel_gap, "lp_full_hour_calendar": lp_starts,
               "lp_full_hour_calendar_incremental_usd": lp_eval["incremental_cost_usd"],
               "hourly_lp_pricing_seconds": lp_seconds, "relaxed_model_equals_hourly_lp": validation,
               "weeks_detail": []}
    metrics = ["uc_lp", "uc_held"]
    for wr in week_rows:
        week = wr["week"]
        wrows = [r for r in rows if r["week"] == week]
        lp_all = np.array([r["hourly_lp_increment_usd"] for r in wrows])
        names = [r["outage_branches"] for r in wrows]
        chosen = " ".join(active_branches(model, lp_starts, week))
        it = wr["intact"]
        detail = {"week": week, "configurations": wr["configurations"], "distinct_topologies": wr["distinct_topologies"],
                  "intact_hourly_lp_usd": it["hourly_lp_usd"], "intact_uc_lp_usd": it["uc_lp_usd"],
                  "intact_uc_lp_start_cost_usd": it["uc_lp_start_cost_usd"],
                  "intact_uc_milp_usd": it["uc_milp_usd"], "intact_uc_milp_bound_usd": it["uc_milp_bound_usd"],
                  "intact_uc_milp_gap": it["uc_milp_gap"], "intact_uc_milp_seconds": it["uc_milp_seconds"],
                  "intact_uc_milp_start_cost_usd": it["uc_milp_start_cost_usd"],
                  "intact_uc_milp_starts": it["uc_milp_starts"], "intact_uc_milp_message": it["uc_milp_message"],
                  "lp_calendar_configuration": chosen,
                  "hourly_lp_mean_increment_usd": float(lp_all.mean()), "hourly_lp_max_increment_usd": float(lp_all.max()),
                  "hourly_lp_best": names[int(lp_all.argmin())], "hourly_lp_best_increment_usd": float(lp_all.min()),
                  "hourly_lp_lp_calendar_increment_usd": float(lp_all[names.index(chosen)]),
                  "hourly_lp_lp_calendar_rank": int((lp_all < lp_all[names.index(chosen)] - 1e-6).sum()) + 1}
        for m in metrics:
            ok = [i for i, r in enumerate(wrows) if r[f"{m}_increment_usd"] is not None]
            inc = np.array([wrows[i][f"{m}_increment_usd"] for i in ok])
            lp = lp_all[ok]
            detail[f"{m}_feasible_configurations"] = len(ok)
            detail[f"{m}_spearman"] = float(spearmanr(lp, inc).statistic)
            detail[f"{m}_kendall"] = float(kendalltau(lp, inc).statistic)
            detail[f"{m}_mean_increment_usd"] = float(inc.mean())
            detail[f"{m}_max_increment_usd"] = float(inc.max())
            detail[f"{m}_hourly_lp_mean_increment_same_set_usd"] = float(lp.mean())
            detail[f"{m}_mean_abs_increment_change_usd"] = float(np.abs(inc - lp).mean())
            detail[f"{m}_best"] = names[ok[int(inc.argmin())]]
            detail[f"{m}_best_increment_usd"] = float(inc.min())
            value = wrows[names.index(chosen)][f"{m}_increment_usd"]
            detail[f"{m}_lp_calendar_increment_usd"] = value
            detail[f"{m}_lp_calendar_rank"] = None if value is None else int((inc < value - 1e-6).sum()) + 1
        summary["weeks_detail"].append(detail)
    # Calendar test: swap the studied weeks' hourly-LP increments for UC increments and re-solve.
    old = model.nvars - len(model.configurations)
    for m in metrics:
        lookup = {(r["week"], r["outage_branches"]): r[f"{m}_increment_usd"] for r in rows}
        saved, saved_upper = model.objective.copy(), model.upper.copy()
        for k, c in enumerate(model.configurations):
            if c["week"] in weeks:
                value = lookup[(c["week"], " ".join(sorted(c["branches"])))]
                if value is None:
                    model.upper[old + k] = 0  # No zero-shedding dispatch under the held commitment.
                else:
                    model.objective[old + k] = value / model.scale
        rep, starts = model.solve(time_limit=120)
        model.objective, model.upper = saved, saved_upper
        ev = model.evaluate(starts, full_hours=True)

        def uc_cost(calendar):
            values = [lookup[(week, " ".join(active_branches(model, calendar, week)))] for week in weeks]
            return None if None in values else sum(values)

        def lp_cost(evaluation):
            return sum(r["incremental_usd"] for r in evaluation["weekly"] if r["week"] in weeks)
        summary[f"{m}_calendar"] = {
            "starts": starts, "changed": starts != lp_starts,
            "hybrid_objective_usd": rep["incumbent_incremental_usd"],
            "full_year_hourly_lp_incremental_usd": ev["incremental_cost_usd"],
            "studied_weeks_hourly_lp_increment_usd": lp_cost(ev),
            "studied_weeks_uc_increment_usd": uc_cost(starts),
            "lp_calendar_studied_weeks_hourly_lp_increment_usd": lp_cost(lp_eval),
            "lp_calendar_studied_weeks_uc_increment_usd": uc_cost(lp_starts)}
        print(m, summary[f"{m}_calendar"], flush=True)
    summary["total_seconds"] = time.perf_counter() - started
    write_json(out / "summary.json", summary)
    return augment(output)


def augment(output="results/extensions/unit_commitment"):
    """Add table-ready derived numbers (from the CSVs written by run) to summary.json."""
    out = Path(output)
    summary = json.loads((out / "summary.json").read_text())
    rows = list(csv.DictReader(open(out / "configuration_costs.csv")))
    solves = list(csv.DictReader(open(out / "topology_solves.csv")))
    keys = ("hourly_lp", "uc_lp", "uc_held")
    for detail in summary["weeks_detail"]:
        week = str(detail["week"])
        intact = next(s for s in solves if s["week"] == week and s["outage_branches"] == "")
        detail["intact_uc_held_usd"] = float(intact["uc_held_usd"])
        detail["intact_uc_lp_minus_hourly_lp_usd"] = detail["intact_uc_lp_usd"] - detail["intact_hourly_lp_usd"]
        detail["intact_uc_milp_minus_hourly_lp_usd"] = detail["intact_uc_milp_usd"] - detail["intact_hourly_lp_usd"]
        detail["intact_uc_milp_bound_minus_uc_lp_usd"] = detail["intact_uc_milp_bound_usd"] - detail["intact_uc_lp_usd"]
        wrows = [r for r in rows if r["week"] == week]
        detail["min_increment_usd"] = {k: min(float(r[f"{k}_increment_usd"]) for r in wrows) for k in keys}
        detail["increments_by_configuration_usd"] = {
            r["outage_branches"]: {k: float(r[f"{k}_increment_usd"]) for k in keys} for r in wrows}
        # Mean increment with a branch out minus mean without it, over this week's configurations.
        effects = {}
        for branch in sorted({b for r in wrows for b in r["outage_branches"].split()}):
            inside = [r for r in wrows if branch in r["outage_branches"].split()]
            outside = [r for r in wrows if branch not in r["outage_branches"].split()]
            effects[branch] = {k: float(np.mean([float(r[f"{k}_increment_usd"]) for r in inside])
                                        - np.mean([float(r[f"{k}_increment_usd"]) for r in outside])) for k in keys}
        detail["branch_effect_usd"] = effects
    lp = summary["lp_full_hour_calendar"]
    for m in ("uc_lp", "uc_held"):
        cal = summary[f"{m}_calendar"]
        cal["moved_jobs"] = {j: [lp[j], s] for j, s in cal["starts"].items() if s != lp[j]}
        cal["studied_weeks_uc_saving_vs_lp_calendar_usd"] = (cal["lp_calendar_studied_weeks_uc_increment_usd"]
                                                             - cal["studied_weeks_uc_increment_usd"])
    write_json(out / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Weekly unit-commitment pricing of outage configurations")
    parser.add_argument("--weeks", type=int, nargs="*")
    parser.add_argument("--n-weeks", type=int, default=3)
    parser.add_argument("--mip-rel-gap", type=float, default=1e-3)
    parser.add_argument("--time-limit", type=float, default=240)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--output", default="results/extensions/unit_commitment")
    parser.add_argument("--augment-only", action="store_true", help="recompute derived fields from saved CSVs")
    a = parser.parse_args()
    if a.augment_only:
        augment(a.output)
        raise SystemExit
    run(weeks=a.weeks, n_weeks=a.n_weeks, output=a.output, mip_rel_gap=a.mip_rel_gap, time_limit=a.time_limit, smoke=a.smoke)
