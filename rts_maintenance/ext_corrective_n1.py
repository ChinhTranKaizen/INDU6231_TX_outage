"""Corrective N-1: price post-contingency load shedding instead of forbidding it.

One base dispatch per hour serves the planned topology S with continuous ratings.
Every in-service AC branch k (no exceptions) may fail. Generation and the HVDC
setpoint stay fixed through the failure except that units may run back (d >= 0) to
balance load that is shed (r >= 0). Post-contingency flows follow from the
planned-topology PTDF and LODF and must respect LTE ratings. When k is a bridge,
each island must balance with r and d. The objective is

    base generation cost + VOLL * base shed
      + sum_k pi_k * VOLL * sum_n r_nk,      pi_k = Perm OutRate_k / 8760.

Contingency blocks (r_k, d_k and their rows) and flow rows enter by constraint
generation; an omitted block means r_k = d_k = 0, which the check verifies, so the
final LP is the exact optimum of the full model.

Run: python -m rts_maintenance.ext_corrective_n1 [branches|calendars|budget|all]
"""
import csv
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from scipy.optimize import linprog
from scipy.sparse import coo_matrix, csr_matrix, vstack
from scipy.sparse.csgraph import connected_components

from .configuration import ConfigurationModel
from .io import read_csv, write_csv, write_json
from .power import Dispatch
from .security import SecurityDispatch

VOLL = 10_000.0  # USD/MWh, matches the processed manifest
HOURS_PER_YEAR = 8760.0
OUT = Path("results/extensions/corrective_n1")
BLOCKED_22 = ["A3", "A4", "A5", "A8", "A9", "A10", "A19", "A23",
              "B3", "B4", "B5", "B8", "B9", "B10", "B19", "B23",
              "C3", "C4", "C5", "C8", "C9", "C10"]
POCKET_4 = ["B12-1", "B13-2", "C12-1", "C13-2"]
TOL = 1e-6


class CorrectiveDispatch(SecurityDispatch):
    """Expected-cost N-1 dispatch with priced post-contingency load shedding."""

    def __init__(self, processed="data/processed", raw="data/raw", voll=VOLL, cache_size=256):
        # No contingency exceptions: B11 and C11 become priced exposure instead.
        super().__init__(processed, cache_size=cache_size, contingency_exceptions=(),
                         post_contingency_rating="lte", raw=raw)
        with open(Path(raw) / "RTS_Data/SourceData/branch.csv") as handle:
            rows = {r["UID"]: r for r in csv.DictReader(handle)}
        self.voll = voll
        self.outrate = np.array([float(rows[i]["Perm OutRate"]) for i in self.ids])  # outages/year
        self.mttr = np.array([float(rows[i]["Duration"]) for i in self.ids])  # hours
        self.pi = self.outrate / HOURS_PER_YEAR  # failure probability per hour
        self.base_ratings = np.array([float(b["rating_mw"]) for b in self.branches])
        self.gen_bus = np.array([int(g["bus_index"]) for g in self.generators])
        self.gen_buses = np.unique(self.gen_bus)
        # VOLL in the base LP comes from the manifest; keep both identical.
        if abs(self.manifest["voll_usd_per_mwh"] - voll) > 1e-9:
            raise ValueError("VOLL differs from the processed manifest")

    def corrective_topology(self, outages):
        top = self.topology(outages)
        if "ptdf" in top:
            return top
        active = top["active"]
        a = self.incidence[active]
        ncomp, labels = connected_components(coo_matrix(np.abs(a).T @ np.abs(a)), directed=False)
        grounded = {int(np.flatnonzero(labels == c)[0]) for c in range(ncomp)}
        keep = [n for n in range(self.nn) if n not in grounded]
        reduced = a[:, keep]
        lap = reduced.T @ (self.susceptance[active, None] * reduced)
        ptdf = np.zeros((len(active), self.nn))
        ptdf[:, keep] = (self.susceptance[active, None] * reduced) @ np.linalg.inv(lap)
        top["ptdf"] = ptdf  # flow on active branch per MW injected at bus, withdrawn at its component's ground
        top["labels"] = labels
        top["ncomp"] = ncomp
        top["bridge_set"] = set(top["bridges"])
        return top

    def post_flows(self, top, f, delta, c):
        """Post-contingency flows on active branches when active column c fails."""
        ptdf, lodf = top["ptdf"], top["lodf"]
        g = f + ptdf @ delta if delta is not None else f.copy()
        if c in top["bridge_set"]:
            post = g
            mismatch = g[c]
        else:
            post = g + lodf[:, c] * g[c]
            mismatch = 0.0
        post = post.copy()
        post[c] = 0.0
        return post, mismatch

    def solve(self, hour, outages=(), allow_shedding=True, return_state=False):
        if not 0 <= hour < len(self.demand):
            raise ValueError("Hour index outside modeled horizon")
        outages = frozenset(outages)
        top = self.corrective_topology(outages)
        active, contingencies = top["active"], top["contingencies"]
        na = len(active)
        demand = self.demand[hour]
        load_buses = np.flatnonzero(demand > 1e-9)
        gen_buses = self.gen_buses
        nr, nd = len(load_buses), len(gen_buses)
        base_matrix = self.matrix(outages)
        base_rhs = np.r_[demand, np.zeros(base_matrix.shape[0] - self.nn)]
        base_bounds = self.bounds(hour, outages, True)  # base shedding allowed at VOLL
        nbase = self.nvars
        lte = self.ratings[active]
        blocks = {}  # contingency column c -> block offset
        flow_rows = set()  # (i, c, sign)
        iterations = 0
        started = time.perf_counter()
        while True:
            nblk = len(blocks)
            ntot = nbase + nblk * (nr + nd)
            cost = np.r_[self.objective, np.zeros(nblk * (nr + nd))]
            bounds = list(base_bounds)
            order = sorted(blocks, key=blocks.get)
            for c in order:
                k = int(active[c])
                cost[nbase + blocks[c] * (nr + nd): nbase + blocks[c] * (nr + nd) + nr] = self.pi[k] * self.voll
                bounds += [(0, float(demand[n])) for n in load_buses] + [(0, None)] * nd
            eq_r, eq_c, eq_v, eq_b = [], [], [], []
            ub_r, ub_c, ub_v, ub_b = [], [], [], []
            erow, urow = 0, 0
            for c in order:
                off = nbase + blocks[c] * (nr + nd)
                rcols = off + np.arange(nr)
                dcols = off + nr + np.arange(nd)
                # Delta_n = r_n - d_n. Component balance: sum over each component of S.
                for comp in range(top["ncomp"]):
                    rm = top["labels"][load_buses] == comp
                    dm = top["labels"][gen_buses] == comp
                    eq_r += [erow] * (rm.sum() + dm.sum())
                    eq_c += rcols[rm].tolist() + dcols[dm].tolist()
                    eq_v += [1.0] * int(rm.sum()) + [-1.0] * int(dm.sum())
                    eq_b.append(0.0)
                    erow += 1
                if c in top["bridge_set"]:
                    # Bridge flow after Delta must vanish: each island balances.
                    prow = top["ptdf"][c]
                    eq_r += [erow] * (1 + nr + nd)
                    eq_c += [self.flow_offset + int(active[c])] + rcols.tolist() + dcols.tolist()
                    eq_v += [1.0] + prow[load_buses].tolist() + (-prow[gen_buses]).tolist()
                    eq_b.append(0.0)
                    erow += 1
                # Runback cannot exceed base output at the bus; shedding cannot exceed served load.
                for m, n in enumerate(gen_buses):
                    gens = np.flatnonzero(self.gen_bus == n)
                    ub_r += [urow] * (1 + len(gens))
                    ub_c += [int(dcols[m])] + gens.tolist()
                    ub_v += [1.0] + [-1.0] * len(gens)
                    ub_b.append(0.0)
                    urow += 1
                for m, n in enumerate(load_buses):
                    ub_r += [urow, urow]
                    ub_c += [int(rcols[m]), self.shed_offset + int(n)]
                    ub_v += [1.0, 1.0]
                    ub_b.append(float(demand[n]))
                    urow += 1
            for (i, c, sign) in sorted(flow_rows):
                # sign * post_flow_i <= LTE_i
                fi, fc = self.flow_offset + int(active[i]), self.flow_offset + int(active[c])
                bridge = c in top["bridge_set"]
                coeffs = {fi: sign * 1.0}
                if not bridge:
                    coeffs[fc] = coeffs.get(fc, 0.0) + sign * top["lodf"][i, c]
                if c in blocks:
                    off = nbase + blocks[c] * (nr + nd)
                    row = top["ptdf"][i] if bridge else top["ptdf"][i] + top["lodf"][i, c] * top["ptdf"][c]
                    for m, n in enumerate(load_buses):
                        coeffs[off + m] = sign * row[n]
                    for m, n in enumerate(gen_buses):
                        coeffs[off + nr + m] = -sign * row[n]
                ub_r += [urow] * len(coeffs)
                ub_c += list(coeffs)
                ub_v += list(coeffs.values())
                ub_b.append(float(lte[i]))
                urow += 1
            a_eq = vstack([csr_matrix((base_matrix.data, base_matrix.indices, base_matrix.indptr),
                                      shape=(base_matrix.shape[0], ntot)),
                           coo_matrix((eq_v, (eq_r, eq_c)), shape=(erow, ntot))]).tocsr()
            b_eq = np.r_[base_rhs, eq_b]
            a_ub = coo_matrix((ub_v, (ub_r, ub_c)), shape=(urow, ntot)).tocsr() if urow else None
            b_ub = np.array(ub_b) if urow else None
            for method in ("highs", "highs-ipm", "highs-ds"):
                res = linprog(cost, A_ub=a_ub, b_ub=b_ub, A_eq=a_eq, b_eq=b_eq, bounds=bounds, method=method)
                if res.status != 4:
                    break
            self.lp_solves += 1
            iterations += 1
            if not res.success:
                raise RuntimeError(f"Corrective LP failed at hour {hour}, outages {sorted(outages)}: {res.message}")
            x = res.x
            f = x[self.flow_offset:self.dc_offset][active]
            new_blocks, new_rows = [], set()
            for c in contingencies:
                delta = None
                if c in blocks:
                    off = nbase + blocks[c] * (nr + nd)
                    delta = np.zeros(self.nn)
                    delta[load_buses] += x[off:off + nr]
                    delta[gen_buses] -= x[off + nr:off + nr + nd]
                post, mismatch = self.post_flows(top, f, delta, c)
                over = np.flatnonzero(np.abs(post) - lte > TOL)
                if (abs(mismatch) > TOL or len(over)) and c not in blocks:
                    new_blocks.append(c)
                for i in over:
                    new_rows.add((int(i), int(c), 1 if post[i] > 0 else -1))
            new_rows -= flow_rows
            if not new_blocks and not new_rows:
                break
            for c in new_blocks:
                blocks[c] = len(blocks)
            flow_rows |= new_rows
            if iterations > 200:
                raise RuntimeError("Corrective constraint generation did not converge")
        summary = self.summarize(hour, outages, SimpleNamespace(x=x[:nbase], fun=res.fun), base_matrix, base_rhs)
        shed_by_k = {}
        runback_by_k = {}
        exposure = 0.0
        for c, b in blocks.items():
            off = nbase + b * (nr + nd)
            r = float(x[off:off + nr].sum())
            if r > 1e-6:
                k = int(active[c])
                shed_by_k[self.ids[k]] = r
                runback_by_k[self.ids[k]] = float(x[off + nr:off + nr + nd].sum())
                exposure += self.pi[k] * self.voll * r
        gen_cost = float(self.costs @ x[:self.ng])
        base_shed = float(x[self.shed_offset:self.nvars].sum())
        worst = max(shed_by_k, key=shed_by_k.get) if shed_by_k else None
        summary.update({
            "objective_usd_per_hour": float(res.fun),
            "generation_cost_usd_per_hour": gen_cost,
            "base_shed_mw": base_shed,
            "base_cost_usd_per_hour": gen_cost + self.voll * base_shed,
            "exposure_usd_per_hour": exposure,
            "expected_unserved_mwh_per_hour": exposure / self.voll,
            "contingencies": len(contingencies),
            "contingencies_with_shedding": len(shed_by_k),
            "worst_conditional_shed_mw": shed_by_k[worst] if worst else 0.0,
            "worst_contingency": worst,
            "shed_by_contingency_mw": shed_by_k,
            "runback_by_contingency_mw": runback_by_k,
            "contingency_blocks": len(blocks), "flow_rows": len(flow_rows),
            "cg_iterations": iterations, "lp_seconds": time.perf_counter() - started,
        })
        objective_check = summary["base_cost_usd_per_hour"] + exposure
        if abs(objective_check - res.fun) > 1e-4 * max(1.0, abs(res.fun)):
            raise RuntimeError(f"Objective decomposition mismatch {objective_check} vs {res.fun}")
        if return_state:
            summary["state"] = {"x": x, "blocks": dict(blocks), "load_buses": load_buses, "nr": nr, "nd": nd}
        return summary


def independent_check(d, hour, outages, summary):
    """Re-verify a corrective solution from scratch: for each contingency, rebuild the
    post-contingency topology S+{k}, apply base injections minus shedding/runback, check
    island balance and solve the DC flows directly (no LODF), against LTE ratings."""
    st = summary["state"]
    x = st["x"]
    nbase = d.nvars
    gen = x[:d.ng]
    inj = np.zeros(d.nn)
    np.add.at(inj, d.gen_bus, gen)
    for i, link in enumerate(d.dc):
        q = x[d.dc_offset + i]
        inj[int(link["from_index"])] -= q
        inj[int(link["to_index"])] += q
    inj -= d.demand[hour] - x[d.shed_offset:d.nvars]
    lte = d.ratings
    worst_over, worst_imbalance, checked = 0.0, 0.0, 0
    top = d.corrective_topology(outages)
    blocks = st["blocks"]
    for c in top["contingencies"]:
        k = int(top["active"][c])
        p = inj.copy()
        if c in blocks:
            off = nbase + blocks[c] * (st["nr"] + st["nd"])
            p[st["load_buses"]] += x[off:off + st["nr"]]
            p[d.gen_buses] -= x[off + st["nr"]:off + st["nr"] + st["nd"]]
        alive = np.array([j for j in range(d.nl) if d.ids[j] not in outages and j != k])
        a = d.incidence[alive]
        ncomp, labels = connected_components(coo_matrix(np.abs(a).T @ np.abs(a)), directed=False)
        for comp in range(ncomp):
            worst_imbalance = max(worst_imbalance, abs(p[labels == comp].sum()))
        grounded = {int(np.flatnonzero(labels == comp)[0]) for comp in range(ncomp)}
        keep = [n for n in range(d.nn) if n not in grounded]
        red = a[:, keep]
        lap = red.T @ (d.susceptance[alive, None] * red)
        theta = np.linalg.solve(lap, p[keep])
        flows = d.susceptance[alive] * (red @ theta)
        worst_over = max(worst_over, float(np.max(np.abs(flows) - lte[alive])))
        checked += 1
    return {"contingencies_checked": checked, "max_post_contingency_overload_mw": max(worst_over, 0.0) if worst_over > 0 else worst_over,
            "max_island_imbalance_mw": worst_imbalance}


def sample_hours(d):
    reps = [(int(r["hour_index"]), int(r["weight_hours"])) for r in d.reps]
    peak = int(d.demand.sum(axis=1).argmax())
    return reps, peak


def branch_study(processed="data/processed", output=OUT):
    """Result (1): exposure of planning out each of the 26 branches, peak and annual average."""
    d = CorrectiveDispatch(processed)
    plain = Dispatch(processed)
    reps, peak = sample_hours(d)
    hours = [peak] + [h for h, _ in reps]
    weights = {h: w for h, w in reps}
    total_weight = sum(weights.values())
    rows, raw = [], {}
    started = time.perf_counter()
    cache = {}

    def get(h, s):
        key = (h, s)
        if key not in cache:
            r = d.solve(h, (s,) if s else ())
            o = plain.solve(h, (s,) if s else (), allow_shedding=True)
            cache[key] = {k: r[k] for k in ("objective_usd_per_hour", "base_cost_usd_per_hour",
                                            "generation_cost_usd_per_hour", "base_shed_mw",
                                            "exposure_usd_per_hour", "worst_conditional_shed_mw",
                                            "worst_contingency", "shed_by_contingency_mw",
                                            "contingencies_with_shedding", "cg_iterations")}
            cache[key]["ordinary_usd_per_hour"] = o["objective_usd_per_hour"]
            cache[key]["ordinary_shed_mw"] = o["shed_mw"]
        return cache[key]

    for h in hours:
        get(h, None)
    intact = {h: cache[(h, None)] for h in hours}
    for n, b in enumerate(BLOCKED_22 + POCKET_4, 1):
        per = {}
        for h in hours:
            r = get(h, b)
            per[h] = {"ordinary_increment": r["ordinary_usd_per_hour"] - intact[h]["ordinary_usd_per_hour"],
                      "base_increment": r["base_cost_usd_per_hour"] - intact[h]["base_cost_usd_per_hour"],
                      "exposure_increment": r["exposure_usd_per_hour"] - intact[h]["exposure_usd_per_hour"],
                      "exposure": r["exposure_usd_per_hour"],
                      "total_increment": r["objective_usd_per_hour"] - intact[h]["objective_usd_per_hour"],
                      "worst_shed_mw": r["worst_conditional_shed_mw"], "worst_k": r["worst_contingency"],
                      # Largest rise in conditional shed over any contingency that exists in both states.
                      "shed_increase_mw": max([r["shed_by_contingency_mw"].get(k, 0.0)
                                               - intact[h]["shed_by_contingency_mw"].get(k, 0.0)
                                               for k in set(r["shed_by_contingency_mw"]) | set(intact[h]["shed_by_contingency_mw"])
                                               if k != b] + [0.0]),
                      "base_shed_mw": r["base_shed_mw"]}
        avg = {key: sum(weights[h] * per[h][key] for h, _ in reps) / total_weight
               for key in ("ordinary_increment", "base_increment", "exposure_increment", "total_increment")}
        rows.append({"branch_id": b, "group": "blocked22" if b in BLOCKED_22 else "pocket4",
                     "outrate_per_year": float(d.outrate[d.ids.index(b)]),
                     "peak_hour_index": peak,
                     "peak_ordinary_increment_usd_per_h": per[peak]["ordinary_increment"],
                     "peak_base_increment_usd_per_h": per[peak]["base_increment"],
                     "peak_exposure_increment_usd_per_h": per[peak]["exposure_increment"],
                     "peak_total_increment_usd_per_h": per[peak]["total_increment"],
                     "peak_worst_conditional_shed_mw": per[peak]["worst_shed_mw"],
                     "peak_worst_contingency": per[peak]["worst_k"],
                     "peak_shed_increase_mw": per[peak]["shed_increase_mw"],
                     "max_sampled_shed_increase_mw": max(p["shed_increase_mw"] for p in per.values()),
                     "peak_base_shed_mw": per[peak]["base_shed_mw"],
                     "avg_ordinary_increment_usd_per_h": avg["ordinary_increment"],
                     "avg_base_increment_usd_per_h": avg["base_increment"],
                     "avg_exposure_increment_usd_per_h": avg["exposure_increment"],
                     "avg_total_increment_usd_per_h": avg["total_increment"],
                     "max_sampled_exposure_increment_usd_per_h": max(p["exposure_increment"] for p in per.values()),
                     "max_sampled_worst_conditional_shed_mw": max(p["worst_shed_mw"] for p in per.values()),
                     "max_sampled_base_shed_mw": max(p["base_shed_mw"] for p in per.values())})
        raw[b] = {str(h): v for h, v in per.items()}
        print(f"[branches] {n}/26 {b} peak exp {per[peak]['exposure_increment']:.2f} "
              f"avg exp {avg['exposure_increment']:.2f} ({time.perf_counter() - started:.0f}s)", flush=True)
    # Independent check on the peak hour for every branch (fresh topology flows, no LODF).
    checks = {}
    for b in [None] + BLOCKED_22 + POCKET_4:
        s = (b,) if b else ()
        r = d.solve(peak, s, return_state=True)
        checks[b or "intact"] = independent_check(d, peak, frozenset(s), r)
    intact_summary = {"peak_hour_index": peak,
                      "peak_exposure_usd_per_h": intact[peak]["exposure_usd_per_hour"],
                      "peak_base_cost_usd_per_h": intact[peak]["base_cost_usd_per_hour"],
                      "peak_ordinary_cost_usd_per_h": intact[peak]["ordinary_usd_per_hour"],
                      "peak_shed_by_contingency_mw": intact[peak]["shed_by_contingency_mw"],
                      "avg_exposure_usd_per_h": sum(weights[h] * intact[h]["exposure_usd_per_hour"] for h, _ in reps) / total_weight,
                      "avg_security_premium_usd_per_h": sum(weights[h] * (intact[h]["base_cost_usd_per_hour"] - intact[h]["ordinary_usd_per_hour"]) for h, _ in reps) / total_weight,
                      "annual_exposure_usd": sum(weights[h] * intact[h]["exposure_usd_per_hour"] for h, _ in reps),
                      "annual_security_premium_usd": sum(weights[h] * (intact[h]["base_cost_usd_per_hour"] - intact[h]["ordinary_usd_per_hour"]) for h, _ in reps)}
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / "branch_exposure.csv", rows)
    write_json(output / "branch_exposure_hourly.json", raw)
    result = {"rows": rows, "intact": intact_summary, "independent_checks_peak": checks,
              "hours": {"peak": peak, "representative": len(reps), "weights_sum": total_weight},
              "lp_solves": d.lp_solves, "seconds": time.perf_counter() - started}
    write_json(output / "branch_study.json", result)
    return result


class CorrectiveConfigurationModel(ConfigurationModel):
    """Configuration MILP priced with the corrective expected-cost dispatch.

    Increments are measured against the intact network priced with the same
    criterion, so they include the change in expected exposure."""

    def dispatch(self, hour, outages=()):
        if not hasattr(self, "cd"):
            self.cd = CorrectiveDispatch(str(self.processed))
        key = (int(hour), tuple(sorted(outages)))
        if key not in self.oracle_cache:
            self.oracle_cache[key] = self.cd.solve(int(hour), outages)
        return self.oracle_cache[key]


def week_breakdown(model, starts):
    """Representative-hour base cost and exposure of a calendar, split by week."""
    active = {t: tuple(j["branch_id"] for j in model.jobs
                       if starts[j["job_id"]] <= t < starts[j["job_id"]] + j["duration_weeks"]) for t in range(1, 53)}
    plain = {}
    pd = Dispatch(str(model.processed))
    out = {"base_increment_usd": 0.0, "exposure_increment_usd": 0.0, "total_increment_usd": 0.0,
           "ordinary_increment_usd": 0.0, "base_shed_mwh": 0.0, "weeks": []}
    for t in model.weeks:
        reps = [r for r in model.reps if int(r["week"]) == t]
        wk = {"week": t, "outages": " ".join(active[t]), "base": 0.0, "exposure": 0.0, "ordinary": 0.0}
        for r in reps:
            h, w = int(r["hour_index"]), int(r["weight_hours"])
            a, b = model.dispatch(h, active[t]), model.dispatch(h)
            wk["base"] += w * (a["base_cost_usd_per_hour"] - b["base_cost_usd_per_hour"])
            wk["exposure"] += w * (a["exposure_usd_per_hour"] - b["exposure_usd_per_hour"])
            out["base_shed_mwh"] += w * a["base_shed_mw"]
            for s in (active[t], ()):
                if (h, s) not in plain:
                    plain[(h, s)] = pd.solve(h, s, allow_shedding=True)["objective_usd_per_hour"]
            wk["ordinary"] += w * (plain[(h, active[t])] - plain[(h, ())])
        out["weeks"].append(wk)
        out["base_increment_usd"] += wk["base"]
        out["exposure_increment_usd"] += wk["exposure"]
        out["ordinary_increment_usd"] += wk["ordinary"]
    out["total_increment_usd"] = out["base_increment_usd"] + out["exposure_increment_usd"]
    return out


def calendar_study(instance="data/instances/s42_j10_k2_narrow", processed="data/processed",
                   screening="data/screening/core10", output=OUT):
    """Result (2): price the core 10-job configurations under the corrective criterion."""
    started = time.perf_counter()
    model = CorrectiveConfigurationModel(instance, processed, screening)
    pricing = time.perf_counter() - started
    report, starts = model.solve(time_limit=120)
    calendars = {"corrective_milp": starts}
    for name, path in (("ordinary_network_milp", "results/core10_configuration/calendar.csv"),
                       ("preventive_four_exception_milp", "results/n_minus_one_pocket_exceptions/core10/calendar.csv")):
        calendars[name] = {r["job_id"]: int(r["start_week"]) for r in read_csv(path)}
    priced = {}
    for name, st in calendars.items():
        ev = model.evaluate(st)  # representative hours, corrective criterion
        brk = week_breakdown(model, st)
        priced[name] = {"starts": st, "corrective_increment_usd": ev["incremental_cost_usd"],
                        "base_increment_usd": brk["base_increment_usd"],
                        "exposure_increment_usd": brk["exposure_increment_usd"],
                        "ordinary_increment_usd": brk["ordinary_increment_usd"],
                        "base_shed_mwh": brk["base_shed_mwh"], "weeks": brk["weeks"]}
        if abs(brk["total_increment_usd"] - ev["incremental_cost_usd"]) > 0.05:
            raise RuntimeError("Week breakdown disagrees with evaluate()")
    if abs(priced["corrective_milp"]["corrective_increment_usd"] - report["incumbent_incremental_usd"]) > 0.05:
        raise RuntimeError("MILP objective disagrees with replay")
    # Independent re-check: fresh oracle, every representative hour of every maintenance
    # week of the corrective calendar, LODF-free post-contingency flows.
    fresh = CorrectiveDispatch(processed)
    st = calendars["corrective_milp"]
    worst = {"max_post_contingency_overload_mw": -np.inf, "max_island_imbalance_mw": 0.0, "states": 0,
             "max_objective_diff_usd_per_h": 0.0}
    for r in model.reps:
        h, t = int(r["hour_index"]), int(r["week"])
        out = tuple(j["branch_id"] for j in model.jobs if st[j["job_id"]] <= t < st[j["job_id"]] + j["duration_weeks"])
        s = fresh.solve(h, out, return_state=True)
        chk = independent_check(fresh, h, frozenset(out), s)
        worst["max_post_contingency_overload_mw"] = max(worst["max_post_contingency_overload_mw"], chk["max_post_contingency_overload_mw"])
        worst["max_island_imbalance_mw"] = max(worst["max_island_imbalance_mw"], chk["max_island_imbalance_mw"])
        worst["max_objective_diff_usd_per_h"] = max(worst["max_objective_diff_usd_per_h"],
            abs(s["objective_usd_per_hour"] - model.dispatch(h, out)["objective_usd_per_hour"]))
        worst["states"] += 1
    # Full-year ordinary replay of the corrective calendar (zero base shedding, no N-1).
    from .configuration import ConfigurationModel as Plain
    plain = Plain(instance, processed, screening)
    full = {}
    for name in ("corrective_milp",):
        ev = plain.evaluate(calendars[name], full_hours=True)
        full[name] = {k: v for k, v in ev.items() if k in ("resolution", "network_feasible", "incremental_cost_usd", "shed_mwh")}
    # Full-hour corrective pricing: every hour of every week in which the calendar
    # has an outage (other weeks have the intact topology and a zero increment).
    full_corrective = {}
    intact_cache = {}
    for name, st in calendars.items():
        acc = {"base_increment_usd": 0.0, "exposure_increment_usd": 0.0, "base_shed_mwh": 0.0, "hours": 0}
        for t in range(1, 53):
            out = tuple(j["branch_id"] for j in model.jobs if st[j["job_id"]] <= t < st[j["job_id"]] + j["duration_weeks"])
            if not out:
                continue
            for h in range((t - 1) * 168, min(t * 168, len(fresh.demand))):
                if h not in intact_cache:
                    intact_cache[h] = fresh.solve(h)
                a, b = fresh.solve(h, out), intact_cache[h]
                acc["base_increment_usd"] += a["base_cost_usd_per_hour"] - b["base_cost_usd_per_hour"]
                acc["exposure_increment_usd"] += a["exposure_usd_per_hour"] - b["exposure_usd_per_hour"]
                acc["base_shed_mwh"] += a["base_shed_mw"]
                acc["hours"] += 1
        acc["corrective_increment_usd"] = acc["base_increment_usd"] + acc["exposure_increment_usd"]
        full_corrective[name] = acc
        print(f"[calendars] full-hour corrective {name}: {acc}", flush=True)
    intact_exposure = sum(int(r["weight_hours"]) * model.dispatch(int(r["hour_index"]))["exposure_usd_per_hour"] for r in model.reps)
    intact_premium = sum(int(r["weight_hours"]) * (model.dispatch(int(r["hour_index"]))["base_cost_usd_per_hour"]
                         - Dispatch.solve(model.cd, int(r["hour_index"]))["objective_usd_per_hour"]) for r in model.reps)
    result = {"solver": report, "pricing_seconds": pricing, "configurations": len(model.configurations),
              "excluded_configurations": model.infeasible_configurations,
              "corrective_lp_solves": model.cd.lp_solves, "representative_states": len(model.oracle_cache),
              "calendars": priced, "independent_recheck_corrective_calendar": worst,
              "ordinary_full_hour_replay": full, "full_hour_corrective": full_corrective,
              "active_weeks_intact_exposure_usd": intact_exposure,
              "active_weeks_intact_security_premium_usd": intact_premium,
              "seconds": time.perf_counter() - started}
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / "configuration_costs.csv", [{"week": c["week"], "outage_branches": " ".join(c["branches"]),
              "cost_usd": c["cost_usd"], "incremental_usd": c["incremental_usd"]} for c in model.configurations])
    write_csv(output / "corrective_calendar.csv", model.calendar_rows(starts))
    write_json(output / "calendar_study.json", result)
    return result


def budget_curve(branch_result, budgets_usd=(10, 20, 30, 50, 75, 100, 150, 200, 300, 500), shed_caps_mw=(50, 100, 150, 200, 250, 300, 400)):
    """Result (3): how many of the 22 always-blocked branches fit an exposure budget."""
    rows = [r for r in branch_result["rows"] if r["group"] == "blocked22"]
    by_budget = [{"budget_usd_per_h": b,
                  "maintainable_peak": int(sum(r["peak_exposure_increment_usd_per_h"] <= b + 1e-9 for r in rows)),
                  "maintainable_all_sampled_hours": int(sum(r["max_sampled_exposure_increment_usd_per_h"] <= b + 1e-9 for r in rows))}
                 for b in budgets_usd]
    by_cap = [{"cap_mw": c,
               "maintainable_peak": int(sum(r["peak_shed_increase_mw"] <= c + 1e-6 for r in rows)),
               "maintainable_all_sampled_hours": int(sum(r["max_sampled_shed_increase_mw"] <= c + 1e-6 for r in rows))}
              for c in shed_caps_mw]
    return {"by_expected_exposure_budget": by_budget, "by_conditional_shed_cap": by_cap}


def main(argv):
    what = argv[1] if len(argv) > 1 else "all"
    OUT.mkdir(parents=True, exist_ok=True)
    summary_path = OUT / "summary.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    summary["assumptions"] = {
        "voll_usd_per_mwh": VOLL, "failure_probability": "Perm OutRate (outages/year, branch.csv) / 8760 per hour",
        "shed_duration_charged_hours": 1, "base_ratings": "continuous", "post_contingency_ratings": "LTE",
        "contingencies": "every in-service AC branch, no exceptions", "corrective_actions":
        "bus load shedding r>=0 and generator runback d>=0 (no upward redispatch, HVDC fixed)",
        "base_shedding": "allowed at VOLL", "hours": "peak-demand hour plus 156 representative hours (weights sum 8736)",
        "time_zone": "source-local (RTS-GMLC), no DST"}
    if what in ("branches", "all", "budget"):
        if what == "budget" and (OUT / "branch_study.json").exists():
            br = json.loads((OUT / "branch_study.json").read_text())
        else:
            br = branch_study()
        summary["branch_study"] = {"rows": br["rows"], "intact": br["intact"], "hours": br["hours"],
                                   "independent_checks_peak": br["independent_checks_peak"],
                                   "lp_solves": br["lp_solves"], "seconds": br["seconds"]}
        summary["budget"] = budget_curve(br)
    if what in ("calendars", "all", "budget"):
        if what == "budget" and (OUT / "calendar_study.json").exists():
            cal = json.loads((OUT / "calendar_study.json").read_text())
        else:
            cal = calendar_study()
        summary["calendar_study"] = {k: v for k, v in cal.items()}
    write_json(summary_path, summary)


if __name__ == "__main__":
    main(sys.argv)
