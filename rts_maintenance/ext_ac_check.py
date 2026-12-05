"""AC power-flow check of DC-based maintenance calendars (extension ``ac_check``).

A Newton-Raphson AC power flow on the RTS-GMLC 73-bus network (pi-model
branches with R, X, charging B and off-nominal taps from the source
``branch.csv``; bus shunts, voltage setpoints and MW/MVAR load shares from
``bus.csv``; generator reactive limits from ``gen.csv``) takes its active-power
setpoints from the lossless DC dispatch of the same hour and outage set.

Conventions (all stated in the summary JSON):
- Committed generator: DC output above 1e-6 MW, plus the three synchronous
  condensers, which hold voltage at zero MW as in the source case.
- PV buses: buses with a committed unit whose reactive range is nonzero; the
  bus regulates to the units' source voltage setpoint inside the sum of their
  Q limits. A bus that hits a limit switches to PQ at that limit, one worst
  violator per round (MATPOWER ``enforce_q_lims=2``), and returns to PV when
  its voltage sits on the wrong side of the setpoint (one bus per round).
- Slack: the source reference bus 113 sets the angle and absorbs all losses
  (``slack="single"``). ``slack="loss_adjusted"`` re-solves the DC dispatch
  with the AC branch losses added as nodal demand (half at each end) and
  repeats the AC flow until the slack bus returns to its DC setpoint within
  1 MW, so every unit stays inside its DC limits.
- Reactive load: constant power factor per bus, Q_d = P_d * (MVAR Load / MW Load)
  from ``bus.csv``, the same scaling the source applies to its MW time series.
- HVDC link DC1: lossless fixed active injections (-q at 113, +q at 316) from
  the DC dispatch; converter reactive demand is ignored.
- Branch loading: max(|S_from|, |S_to|) in MVA against the continuous rating.
"""
import json
import time
from pathlib import Path

import numpy as np
from scipy.optimize import linprog
from scipy.sparse import csr_matrix, diags, hstack, vstack
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import spsolve

from .io import read_csv, write_csv, write_json
from .power import Dispatch
from .security import SecurityDispatch

BASE_MVA = 100.0
SOURCE = Path("data/raw/RTS_Data/SourceData")
OUTPUT = Path("results/extensions/ac_check")
V_MIN, V_MAX = 0.95, 1.05
CORE_CALENDAR = "results/core10_configuration/calendar.csv"
SECURE_CALENDAR = "results/n_minus_one_pocket_exceptions/core10/calendar.csv"
POCKET_CERTIFICATE = "results/feasibility_sweep/security_certificate.json"


class StateDispatch(Dispatch):
    """Ordinary DC dispatch that also returns the LP solution vector."""

    def summarize(self, hour, outages, result, matrix, rhs):
        summary = super().summarize(hour, outages, result, matrix, rhs)
        summary["state"] = result.x
        return summary

    def solve_with_extra_demand(self, hour, outages, extra_mw):
        """Same LP as ``Dispatch.solve`` with ``extra_mw`` added to nodal demand (no shedding)."""
        outages = frozenset(outages)
        matrix = self.matrix(outages)
        bounds = self.bounds(hour, outages, False)
        rhs = np.r_[self.demand[hour] + extra_mw, np.zeros(matrix.shape[0] - self.nn)]
        result = linprog(self.objective, A_eq=matrix, b_eq=rhs, bounds=bounds, method="highs")
        if not result.success:
            raise RuntimeError(f"Loss-adjusted dispatch infeasible at hour {hour}: {result.message}")
        return {"objective_usd_per_hour": float(result.fun), "state": result.x}


class ACNetwork:
    def __init__(self, processed="data/processed", source=SOURCE):
        self.buses = read_csv(Path(source) / "bus.csv")
        self.branches = read_csv(Path(source) / "branch.csv")
        self.gens = read_csv(Path(source) / "gen.csv")
        pb = read_csv(Path(processed) / "buses.csv")
        pl = read_csv(Path(processed) / "branches.csv")
        pg = read_csv(Path(processed) / "generators.csv")
        if [b["Bus ID"] for b in self.buses] != [b["bus_id"] for b in pb]:
            raise ValueError("Bus order differs between source and processed data")
        if [b["UID"] for b in self.branches] != [b["branch_id"] for b in pl]:
            raise ValueError("Branch order differs between source and processed data")
        if [g["GEN UID"] for g in self.gens] != [g["generator_id"] for g in pg]:
            raise ValueError("Generator order differs between source and processed data")
        self.nn, self.nl, self.ng = len(self.buses), len(self.branches), len(self.gens)
        index = {b["Bus ID"]: i for i, b in enumerate(self.buses)}
        self.bus_ids = [b["Bus ID"] for b in self.buses]
        self.branch_ids = [b["UID"] for b in self.branches]
        self.ref = next(i for i, b in enumerate(self.buses) if b["Bus Type"] == "Ref")
        self.f = np.array([index[b["From Bus"]] for b in self.branches])
        self.t = np.array([index[b["To Bus"]] for b in self.branches])
        self.r = np.array([float(b["R"]) for b in self.branches])
        self.x = np.array([float(b["X"]) for b in self.branches])
        self.bc = np.array([float(b["B"]) for b in self.branches])
        tap = np.array([float(b["Tr Ratio"]) for b in self.branches])
        self.tap = np.where(tap == 0, 1.0, tap)
        self.rating = np.array([float(b["Cont Rating"]) for b in self.branches])
        self.lte = np.array([float(b["LTE Rating"]) for b in self.branches])
        self.ysh = np.array([float(b["MW Shunt G"]) + 1j * float(b["MVAR Shunt B"]) for b in self.buses]) / BASE_MVA
        mw = np.array([float(b["MW Load"]) for b in self.buses])
        mvar = np.array([float(b["MVAR Load"]) for b in self.buses])
        self.q_over_p = np.divide(mvar, mw, out=np.zeros(self.nn), where=mw > 0)
        self.bus_vmag = np.array([float(b["V Mag"]) for b in self.buses])
        self.gbus = np.array([index[g["Bus ID"]] for g in self.gens])
        self.qmax = np.array([float(g["QMax MVAR"]) for g in self.gens])
        self.qmin = np.array([float(g["QMin MVAR"]) for g in self.gens])
        self.pmax = np.array([float(g["PMax MW"]) for g in self.gens])
        self.vset = np.array([float(g["V Setpoint p.u."]) for g in self.gens])
        self.sync = np.array([g["Unit Type"] == "SYNC_COND" for g in self.gens])
        self.base_kv = np.array([float(b["BaseKV"]) for b in self.buses])
        self._ybus = {}

    def admittance(self, outages):
        key = frozenset(outages)
        if key in self._ybus:
            return self._ybus[key]
        on = np.array([b not in key for b in self.branch_ids])
        if not key <= set(self.branch_ids):
            raise ValueError("Unknown outage branch")
        ys = 1 / (self.r + 1j * self.x)
        ytt = (ys + 0.5j * self.bc) * on
        yff = ytt / self.tap ** 2
        yft = -ys / self.tap * on
        ytf = -ys / self.tap * on
        nl, nn = self.nl, self.nn
        rows = np.arange(nl)
        cf = csr_matrix((np.ones(nl), (rows, self.f)), shape=(nl, nn))
        ct = csr_matrix((np.ones(nl), (rows, self.t)), shape=(nl, nn))
        yf = diags(yff) @ cf + diags(yft) @ ct
        yt = diags(ytf) @ cf + diags(ytt) @ ct
        ybus = (cf.T @ yf + ct.T @ yt + diags(self.ysh)).tocsr()
        adjacency = csr_matrix((np.ones(on.sum()), (self.f[on], self.t[on])), shape=(nn, nn))
        if connected_components(adjacency, directed=False)[0] != 1:
            raise RuntimeError(f"Outage set {sorted(key)} islands the AC network")
        self._ybus[key] = (ybus, yf.tocsr(), yt.tocsr(), on)
        return self._ybus[key]

    @staticmethod
    def _derivatives(ybus, v):
        ibus = ybus @ v
        dv = diags(v)
        di = diags(ibus)
        dvn = diags(v / np.abs(v))
        ds_dvm = dv @ np.conj(ybus @ dvn) + np.conj(di) @ dvn
        ds_dva = 1j * dv @ np.conj(di - ybus @ dv)
        return ds_dvm, ds_dva

    def newton(self, ybus, sbus, v0, pv, pq, tol=1e-8, max_iter=40):
        """Polar Newton-Raphson with step halving when the max mismatch grows."""
        v = v0.copy()
        vm, va = np.abs(v), np.angle(v)
        pvpq = np.r_[pv, pq]

        def mismatch(vv):
            mis = vv * np.conj(ybus @ vv) - sbus
            return np.r_[mis.real[pvpq], mis.imag[pq]]

        fvec = mismatch(v)
        norm = np.abs(fvec).max(initial=0)
        for it in range(max_iter + 1):
            if norm < tol:
                return v, True, it, norm
            if it == max_iter or not np.isfinite(norm):
                break
            ds_dvm, ds_dva = self._derivatives(ybus, v)
            j11 = ds_dva[pvpq][:, pvpq].real
            j12 = ds_dvm[pvpq][:, pq].real
            j21 = ds_dva[pq][:, pvpq].imag
            j22 = ds_dvm[pq][:, pq].imag
            jac = vstack([hstack([j11, j12]), hstack([j21, j22])]).tocsc()
            dx = spsolve(jac, -fvec)
            if not np.isfinite(dx).all():
                break
            step = 1.0
            while True:
                va_new, vm_new = va.copy(), vm.copy()
                va_new[pvpq] += step * dx[:len(pvpq)]
                vm_new[pq] += step * dx[len(pvpq):]
                v_new = vm_new * np.exp(1j * va_new)
                f_new = mismatch(v_new)
                n_new = np.abs(f_new).max(initial=0)
                if n_new < norm or step < 1 / 64:
                    break
                step /= 2
            va, vm, v, fvec, norm = va_new, vm_new, v_new, f_new, n_new
        return v, False, it, norm

    def solve(self, pg_mw, demand_mw, dc_inj_mw, outages=(), committed=None, va0=None, enforce_q=True):
        """AC power flow with Q-limit enforcement. ``pg_mw`` is the 158-unit active setpoint."""
        ybus, yf, yt, on = self.admittance(outages)
        if committed is None:
            committed = (pg_mw > 1e-6) | self.sync
        qd = demand_mw * self.q_over_p
        regulating = committed & (self.qmax > self.qmin)
        bus_qmax = np.bincount(self.gbus[regulating], self.qmax[regulating], self.nn)
        bus_qmin = np.bincount(self.gbus[regulating], self.qmin[regulating], self.nn)
        vtarget = self.bus_vmag.copy()
        for g in np.flatnonzero(regulating):
            vtarget[self.gbus[g]] = self.vset[g]
        is_pv = np.zeros(self.nn, bool)
        is_pv[self.gbus[regulating]] = True
        is_pv[self.ref] = False
        pgen_bus = np.bincount(self.gbus, pg_mw, self.nn)
        qfix = np.zeros(self.nn)  # Q of buses converted from PV to PQ at a limit
        v = np.where(is_pv | (np.arange(self.nn) == self.ref), vtarget, 1.0).astype(complex)
        if va0 is not None:
            v = v * np.exp(1j * (va0 - va0[self.ref]))
        limit = np.zeros(self.nn, int)  # +1 at Qmax, -1 at Qmin (bus treated as PQ)
        backs = np.zeros(self.nn, int)  # back-switch count per bus; capped to stop PV/PQ cycling
        iterations, rounds, settled = 0, 0, False
        while rounds < 400:
            rounds += 1
            pv = np.flatnonzero(is_pv)
            pq = np.flatnonzero(~is_pv & (np.arange(self.nn) != self.ref))
            sbus = ((pgen_bus - demand_mw + dc_inj_mw) + 1j * (qfix - qd)) / BASE_MVA
            v, ok, it, norm = self.newton(ybus, sbus, v, pv, pq)
            iterations += it
            if not ok:
                return {"converged": False, "nr_iterations": iterations, "mismatch_pu": float(norm),
                        "pv_to_pq_switches": []}
            if not enforce_q:
                settled = True
                break
            s_inj = v * np.conj(ybus @ v) * BASE_MVA
            qg_bus = s_inj.imag + qd
            excess = np.maximum(qg_bus[pv] - bus_qmax[pv], bus_qmin[pv] - qg_bus[pv])
            if excess.max(initial=0) > 1e-6:
                # Switch only the worst violator per round (MATPOWER enforce_q_lims=2).
                worst = pv[int(excess.argmax())]
                high = qg_bus[worst] > bus_qmax[worst]
                over = np.array([worst] if high else [], int)
                under = np.array([] if high else [worst], int)
                # Ramp the new PQ buses from their current Q to the limit in ten warm-started
                # steps, so Newton stays on the high-voltage solution branch.
                start = qfix.copy()
                start[over], start[under] = qg_bus[over], qg_bus[under]
                is_pv[over], limit[over] = False, 1
                is_pv[under], limit[under] = False, -1
                goal = qfix.copy()
                goal[over], goal[under] = bus_qmax[over], bus_qmin[under]
                pv = np.flatnonzero(is_pv)
                pq = np.flatnonzero(~is_pv & (np.arange(self.nn) != self.ref))
                for alpha in np.arange(1, 10) / 10:
                    qfix = start + alpha * (goal - start)
                    sbus = ((pgen_bus - demand_mw + dc_inj_mw) + 1j * (qfix - qd)) / BASE_MVA
                    v_try, ok, it, _ = self.newton(ybus, sbus, v, pv, pq)
                    iterations += it
                    if ok:
                        v = v_try
                qfix = goal
                continue
            # Back-switch one bus whose voltage sits on the wrong side of its setpoint:
            # a unit at Qmax above setpoint, or at Qmin below it, could regulate again.
            vm_now = np.abs(v)
            wrong = np.where(limit == 1, vm_now - vtarget, np.where(limit == -1, vtarget - vm_now, 0.0))
            wrong[backs >= 3] = 0.0
            n = int(wrong.argmax())
            if wrong[n] <= 1e-4:
                settled = True
                break
            backs[n] += 1
            is_pv[n], limit[n], qfix[n] = True, 0, 0.0
            # Ramp the restored PV setpoint from the present magnitude in ten warm-started steps.
            pv = np.flatnonzero(is_pv)
            pq = np.flatnonzero(~is_pv & (np.arange(self.nn) != self.ref))
            sbus = ((pgen_bus - demand_mw + dc_inj_mw) + 1j * (qfix - qd)) / BASE_MVA
            start_vm = abs(v[n])
            for alpha in np.arange(1, 10) / 10:
                v_try = v.copy()
                v_try[n] = (start_vm + alpha * (vtarget[n] - start_vm)) * np.exp(1j * np.angle(v[n]))
                v_try, ok, it, _ = self.newton(ybus, sbus, v_try, pv, pq)
                iterations += it
                if ok:
                    v = v_try
            v[n] = vtarget[n] * np.exp(1j * np.angle(v[n]))
        vm_now = np.abs(v)
        wrong_side = np.where(limit == 1, vm_now - vtarget, np.where(limit == -1, vtarget - vm_now, 0.0))
        switched = [{"bus": self.bus_ids[n], "limit": "max" if limit[n] > 0 else "min", "q_mvar": float(qfix[n])}
                    for n in np.flatnonzero(limit)]
        s_inj = v * np.conj(ybus @ v) * BASE_MVA
        vf, vt = v[self.f], v[self.t]
        sf = vf * np.conj(yf @ v) * BASE_MVA
        st = vt * np.conj(yt @ v) * BASE_MVA
        mva = np.maximum(np.abs(sf), np.abs(st)) * on
        loss = (sf + st).real * on
        vm = np.abs(v)
        ref_pg = s_inj[self.ref].real + demand_mw[self.ref] - dc_inj_mw[self.ref]
        ref_qg = s_inj[self.ref].imag + qd[self.ref]
        ref_units = np.flatnonzero(self.gbus == self.ref)
        return {"converged": True, "nr_iterations": iterations, "v": v, "vm": vm,
                "sf_mva": sf, "st_mva": st, "mva": mva, "branch_loss_mw": loss,
                "losses_mw": float(loss.sum()),
                "losses_check_mw": float(s_inj.real.sum()),
                "slack_pg_mw": float(ref_pg), "slack_dc_pg_mw": float(pgen_bus[self.ref]),
                "slack_qg_mvar": float(ref_qg),
                "slack_unit_pmax_mw": float(self.pmax[ref_units].sum()),
                "pv_to_pq_switches": switched, "qg_bus": s_inj.imag + qd,
                "q_limits_settled": settled, "q_limit_rounds": rounds,
                "max_wrong_side_v_pu": float(np.maximum(wrong_side, 0).max(initial=0))}


def dc_injection(dispatch, state):
    inj = np.zeros(dispatch.nn)
    q = state[dispatch.dc_offset:dispatch.angle_offset]
    for k, link in enumerate(dispatch.dc):
        inj[int(link["from_index"])] -= q[k]
        inj[int(link["to_index"])] += q[k]
    return inj


def committed_units(ac, pg, available, commitment):
    if commitment == "dispatched":
        return (pg > 1e-6) | ac.sync
    if commitment == "all_available":
        # Optimistic: every unit with availability this hour is online for voltage control.
        return (pg > 1e-6) | ac.sync | (available > 1e-6)
    raise ValueError(commitment)


def robust_solve(ac, dispatch, pg, demand, dcinj, outages, committed, state):
    """DC-angle warm start, then flat start; on failure, bisect the largest solvable
    uniform scale of load and generation (a loadability diagnostic, not a solution)."""
    va0 = state[dispatch.angle_offset:dispatch.shed_offset]
    res = ac.solve(pg, demand, dcinj, outages, committed=committed, va0=va0)
    if not res["converged"]:
        res = ac.solve(pg, demand, dcinj, outages, committed=committed)
    if not res["converged"]:
        lo, hi = 0.0, 1.0
        for _ in range(12):
            mid = 0.5 * (lo + hi)
            trial = ac.solve(mid * pg, mid * demand, mid * dcinj, outages, committed=committed, va0=mid * va0)
            lo, hi = (mid, hi) if trial["converged"] else (lo, mid)
        res["max_solvable_scale"] = lo
    return res


def assess(ac, dispatch, hour, outages, state, slack="single", available=None, label=None,
           commitment="dispatched", redispatch=None):
    """Run the AC check for one hour/outage set from a DC state vector."""
    demand = dispatch.demand[hour]
    available = dispatch.capacity[hour] if available is None else available
    pg = state[:dispatch.ng].copy()
    dcinj = dc_injection(dispatch, state)
    dc_flows = state[dispatch.flow_offset:dispatch.dc_offset]
    committed = committed_units(ac, pg, available, commitment)
    res = robust_solve(ac, dispatch, pg, demand, dcinj, outages, committed, state)
    rounds = 0
    redispatch_failed = False
    if redispatch is None:
        def redispatch(extra):
            return dispatch.solve_with_extra_demand(hour, outages, extra)["state"]
    if slack == "loss_adjusted" and res["converged"]:
        for rounds in range(1, 11):
            extra = np.zeros(ac.nn)
            np.add.at(extra, ac.f, 0.5 * res["branch_loss_mw"])
            np.add.at(extra, ac.t, 0.5 * res["branch_loss_mw"])
            try:
                state = redispatch(extra)
            except RuntimeError as exc:
                if "infeasible" not in str(exc).lower():
                    raise
                redispatch_failed = True
                break
            pg = state[:dispatch.ng].copy()
            dcinj = dc_injection(dispatch, state)
            dc_flows = state[dispatch.flow_offset:dispatch.dc_offset]
            committed = committed | (pg > 1e-6)
            res = robust_solve(ac, dispatch, pg, demand, dcinj, outages, committed, state)
            if not res["converged"] or abs(res["slack_pg_mw"] - res["slack_dc_pg_mw"]) < 1.0:
                break
    row = {"label": label, "hour_index": int(hour), "outages": " ".join(sorted(outages)), "slack_mode": slack,
           "converged": bool(res["converged"]), "nr_iterations": res["nr_iterations"],
           "loss_adjust_rounds": rounds, "pv_to_pq_switches": len(res["pv_to_pq_switches"]),
           "q_limits_settled": res.get("q_limits_settled"),
           "max_wrong_side_v_pu": res.get("max_wrong_side_v_pu"),
           "demand_mw": float(demand.sum()), "commitment": commitment,
           "loss_redispatch_infeasible": redispatch_failed,
           "committed_units": int(committed.sum())}
    if not res["converged"]:
        row["max_solvable_scale"] = res.get("max_solvable_scale")
        row["ac_clean"] = False
        return row, res
    vm, mva = res["vm"], res["mva"]
    on = np.array([b not in set(outages) for b in ac.branch_ids])
    loading = np.where(on, mva / ac.rating, 0)
    worst = int(loading.argmax())
    low, high = np.flatnonzero(vm < V_MIN - 1e-9), np.flatnonzero(vm > V_MAX + 1e-9)
    over = np.flatnonzero(loading > 1 + 1e-9)
    p_from = res["sf_mva"].real
    row.update({
        "losses_mw": res["losses_mw"], "losses_pct_of_demand": 100 * res["losses_mw"] / float(demand.sum()),
        "slack_pg_mw": res["slack_pg_mw"], "slack_dc_pg_mw": res["slack_dc_pg_mw"],
        "slack_unit_available_mw": float(available[ac.gbus == ac.ref].sum()),
        "slack_qg_mvar": res["slack_qg_mvar"],
        "vmin_pu": float(vm.min()), "vmin_bus": ac.bus_ids[int(vm.argmin())],
        "vmax_pu": float(vm.max()), "vmax_bus": ac.bus_ids[int(vm.argmax())],
        "buses_below_0p95": len(low), "buses_above_1p05": len(high),
        "low_voltage_buses": " ".join(ac.bus_ids[i] for i in low),
        "high_voltage_buses": " ".join(ac.bus_ids[i] for i in high),
        "max_loading_pct": 100 * float(loading[worst]), "max_loading_branch": ac.branch_ids[worst],
        "max_flow_mva": float(mva[worst]),
        "branches_over_cont": len(over), "overloaded_branches": " ".join(ac.branch_ids[i] for i in over),
        "branches_over_lte": int((np.where(on, mva / ac.lte, 0) > 1 + 1e-9).sum()),
        "max_dc_loading_pct": 100 * float((np.abs(dc_flows) / ac.rating).max()),
        "max_abs_ac_minus_dc_mw": float(np.abs(np.where(on, p_from - dc_flows, 0)).max()),
        "switched_buses": " ".join(f"{s['bus']}:{s['limit']}" for s in res["pv_to_pq_switches"]),
    })
    row["slack_above_available"] = bool(row["slack_pg_mw"] > row["slack_unit_available_mw"] + 1e-6)
    row["slack_below_zero"] = bool(row["slack_pg_mw"] < -1.0)
    row["ac_clean"] = bool(row["converged"] and not low.size and not high.size and not over.size)
    return row, res


def calendar_weeks(path):
    jobs = read_csv(path)
    weeks = {}
    for j in jobs:
        for w in range(int(j["start_week"]), int(j["finish_week"]) + 1):
            weeks.setdefault(w, []).append(j["branch_id"])
    return {w: sorted(b) for w, b in sorted(weeks.items())}


def summarize(rows):
    conv = [r for r in rows if r["converged"]]
    out = {"cases": len(rows), "converged": len(conv), "nonconverged": len(rows) - len(conv)}
    scales = [r["max_solvable_scale"] for r in rows if not r["converged"] and r.get("max_solvable_scale") is not None]
    if scales:
        out.update({"nonconverged_max_solvable_scale_min": min(scales),
                    "nonconverged_max_solvable_scale_median": float(np.median(scales)),
                    "nonconverged_max_solvable_scale_max": max(scales)})
    if not conv:
        return out
    out.update({
        "cases_with_low_voltage": sum(r["buses_below_0p95"] > 0 for r in conv),
        "cases_with_high_voltage": sum(r["buses_above_1p05"] > 0 for r in conv),
        "cases_with_overload": sum(r["branches_over_cont"] > 0 for r in conv),
        "cases_ac_clean": sum(r["ac_clean"] for r in conv),
        "vmin_pu": min(r["vmin_pu"] for r in conv), "vmax_pu": max(r["vmax_pu"] for r in conv),
        "max_loading_pct": max(r["max_loading_pct"] for r in conv),
        "max_loading_branch": max(conv, key=lambda r: r["max_loading_pct"])["max_loading_branch"],
        "losses_mw_min": min(r["losses_mw"] for r in conv), "losses_mw_max": max(r["losses_mw"] for r in conv),
        "losses_mw_mean": float(np.mean([r["losses_mw"] for r in conv])),
        "losses_pct_max": max(r["losses_pct_of_demand"] for r in conv),
        "cases_slack_above_available": sum(r["slack_above_available"] for r in conv),
        "cases_slack_below_zero": sum(r["slack_below_zero"] for r in conv),
        "pv_to_pq_switches_max": max(r["pv_to_pq_switches"] for r in conv),
        "q_limits_unsettled": sum(not r["q_limits_settled"] for r in conv),
        "cases_wrong_side_above_0p01pu": sum(r["max_wrong_side_v_pu"] > 0.01 for r in conv),
        "max_abs_ac_minus_dc_mw": max(r["max_abs_ac_minus_dc_mw"] for r in conv),
    })
    return out


def validate_source_case(ac):
    """Ybus and Newton checks against the solved RTS-GMLC case in bus.csv (V Mag, V Angle).

    (a) At buses without generators, the source voltages must reproduce -P_d and -Q_d.
    (b) A power flow driven by the injections implied at generator buses, with PV
        setpoints at the source magnitudes, must return the source voltages.
    """
    pd = np.array([float(b["MW Load"]) for b in ac.buses])
    qd = np.array([float(b["MVAR Load"]) for b in ac.buses])
    vm = np.array([float(b["V Mag"]) for b in ac.buses])
    va = np.radians([float(b["V Angle"]) for b in ac.buses])
    v = vm * np.exp(1j * va)
    ybus = ac.admittance(())[0]
    s_inj = v * np.conj(ybus @ v) * BASE_MVA
    has_gen = np.bincount(ac.gbus, minlength=ac.nn) > 0
    p_err = np.abs(s_inj.real + pd)[~has_gen]
    q_err = np.abs(s_inj.imag + qd)[~has_gen]
    # (b) Put the implied bus injections on one unit per generator bus and solve.
    pg = np.zeros(ac.ng)
    first = {}
    for g in range(ac.ng):
        first.setdefault(int(ac.gbus[g]), g)
    gens = np.array(sorted(first.values()))
    pg[gens] = s_inj.real[ac.gbus[gens]] + pd[ac.gbus[gens]]
    committed = np.zeros(ac.ng, bool)
    committed[gens] = True
    saved = ac.vset.copy(), ac.qmax.copy(), ac.qmin.copy()
    ac.vset = vm[ac.gbus]
    ac.qmax, ac.qmin = np.full(ac.ng, 1e4), np.full(ac.ng, -1e4)
    try:
        res = ac.solve(pg, pd, np.zeros(ac.nn), (), committed=committed, enforce_q=False)
    finally:
        ac.vset, ac.qmax, ac.qmin = saved
    va_ac = np.angle(res["v"]) - np.angle(res["v"])[ac.ref] + va[ac.ref]
    loading = res["mva"] / ac.rating
    return {"source_case_vmin_pu": float(vm.min()), "source_case_vmax_pu": float(vm.max()),
            "source_case_max_loading_pct": 100 * float(loading.max()),
            "source_case_max_loading_branch": ac.branch_ids[int(loading.argmax())],
            "source_case_branches_over_cont": int((loading > 1 + 1e-9).sum()),
            "cable_charging_mvar_at_1pu": {ac.branch_ids[k]: 100 * float(ac.bc[k]) for k in np.flatnonzero(ac.bc > 1)},
            "buses_without_generators": int((~has_gen).sum()),
            "max_abs_p_residual_mw": float(p_err.max()), "max_abs_q_residual_mvar": float(q_err.max()),
            "reproduction_converged": bool(res["converged"]), "reproduction_nr_iterations": res["nr_iterations"],
            "reproduction_max_abs_dv_pu": float(np.abs(res["vm"] - vm).max()),
            "reproduction_max_abs_dangle_deg": float(np.degrees(np.abs(va_ac - va)).max()),
            "source_case_losses_mw": float(s_inj.real.sum())}


class SecureStateDispatch(SecurityDispatch):
    def solve_extra(self, hour, outages, extra_mw):
        saved = self.demand[hour].copy()
        self.demand[hour] = saved + extra_mw
        try:
            return self.solve(hour, outages, return_state=True)["state"]
        finally:
            self.demand[hour] = saved


CONFIGS = [("single", "dispatched"), ("loss_adjusted", "dispatched"),
           ("single", "all_available"), ("loss_adjusted", "all_available")]


def summarize_deltas(ds):
    both = [d for d in ds if d["calendar_converged"] and d["intact_converged"]]
    out = {"cases": len(ds), "both_converged": len(both),
           "new_nonconvergence": sum(d["new_nonconvergence"] for d in ds),
           "cured_nonconvergence": sum(d["cured_nonconvergence"] for d in ds),
           "neither_converged": sum(not d["calendar_converged"] and not d["intact_converged"] for d in ds)}
    if both:
        out.update({
            "cases_with_new_low_voltage_bus": sum(bool(d["new_low_voltage_buses"]) for d in both),
            "cases_with_new_high_voltage_bus": sum(bool(d["new_high_voltage_buses"]) for d in both),
            "cases_with_new_overload": sum(bool(d["new_overloaded_branches"]) for d in both),
            "new_overloaded_branches": sorted({b for d in both for b in d["new_overloaded_branches"].split()}),
            "new_low_voltage_buses": sorted({b for d in both for b in d["new_low_voltage_buses"].split()}),
            "delta_losses_mw_min": min(d["delta_losses_mw"] for d in both),
            "delta_losses_mw_max": max(d["delta_losses_mw"] for d in both),
            "delta_losses_mw_mean": float(np.mean([d["delta_losses_mw"] for d in both])),
            "delta_vmin_pu_min": min(d["delta_vmin_pu"] for d in both),
            "delta_vmax_pu_max": max(d["delta_vmax_pu"] for d in both),
            "delta_max_loading_pct_max": max(d["delta_max_loading_pct"] for d in both),
        })
    return out


TABLE_ROWS = [("Intact network, all representative hours", "intact_rep_hours"),
              ("Network-aware calendar, ordinary dispatch", "core10_network_calendar_plain"),
              ("Secure calendar, preventive dispatch", "core10_secure_calendar_secure"),
              ("Secure calendar, ordinary dispatch", "core10_secure_calendar_plain"),
              ("Pocket hours, intact, ordinary dispatch", "pocket_hours_intact_plain"),
              ("Pocket hours, intact, preventive dispatch", "pocket_hours_intact_secure")]


def build_table(groups, deltas):
    """Rows of the report table: primary configuration plus the all-units-on convergence count."""
    table = []
    for label, key in TABLE_ROWS:
        g = groups[f"{key}|single|dispatched"]
        row = {"row": label, "group": key, **{k: g.get(k) for k in (
            "cases", "converged", "cases_with_low_voltage", "cases_with_high_voltage", "cases_with_overload",
            "cases_ac_clean", "vmin_pu", "max_loading_pct", "max_loading_branch", "losses_mw_min", "losses_mw_max")},
            "converged_all_units_on": groups[f"{key}|single|all_available"]["converged"],
            "converged_loss_adjusted": groups[f"{key}|loss_adjusted|dispatched"]["converged"]}
        d = deltas.get(f"{key}|single|dispatched")
        if d:
            row["vs_intact_same_hour"] = d
            row["vs_intact_same_hour_all_units_on"] = deltas[f"{key}|single|all_available"]
        table.append(row)
    return table


def main(output=OUTPUT):
    started = time.perf_counter()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    ac = ACNetwork()
    plain = StateDispatch()
    secure = SecureStateDispatch()
    validation = validate_source_case(ac)
    reps = {(int(r["week"]), r["role"]): int(r["hour_index"]) for r in plain.reps}
    roles = ["peak_net_load", "median_net_load", "minimum_net_load"]
    pocket = json.loads(Path(POCKET_CERTIFICATE).read_text())["infeasible_hour_indices"]
    states = {}
    rows = []

    def dc_state(kind, hour, outages):
        key = (kind, hour, tuple(sorted(outages)))
        if key not in states:
            if kind == "secure":
                states[key] = secure.solve(hour, outages, return_state=True)["state"]
            else:
                states[key] = plain.solve(hour, outages, allow_shedding=False)["state"]
        return states[key]

    def run(group, hour, outages, slack, commitment, kind, extra=None):
        state = dc_state(kind, hour, outages)
        redispatch = (lambda add: secure.solve_extra(hour, outages, add)) if kind == "secure" else None
        row, _ = assess(ac, plain, hour, outages, state, slack=slack, label=group,
                        commitment=commitment, redispatch=redispatch)
        row.update({"group": group, "dispatch": kind, **(extra or {})})
        rows.append(row)
        return row

    deltas = []

    def run_pair(group, hour, outages, slack, commitment, kind, extra):
        cal = run(group, hour, outages, slack, commitment, kind, extra)
        ref = run(group + "_intact_reference", hour, (), slack, commitment, kind, extra)
        d = {"group": group, "slack_mode": slack, "commitment": commitment, "hour_index": hour,
             "outages": " ".join(outages), **extra,
             "calendar_converged": cal["converged"], "intact_converged": ref["converged"],
             "new_nonconvergence": bool(ref["converged"] and not cal["converged"]),
             "cured_nonconvergence": bool(cal["converged"] and not ref["converged"])}
        if cal["converged"] and ref["converged"]:
            def new(key):
                return sorted(set(cal[key].split()) - set(ref[key].split()))
            d.update({"delta_losses_mw": cal["losses_mw"] - ref["losses_mw"],
                      "delta_vmin_pu": cal["vmin_pu"] - ref["vmin_pu"],
                      "delta_vmax_pu": cal["vmax_pu"] - ref["vmax_pu"],
                      "delta_max_loading_pct": cal["max_loading_pct"] - ref["max_loading_pct"],
                      "new_low_voltage_buses": " ".join(new("low_voltage_buses")),
                      "new_high_voltage_buses": " ".join(new("high_voltage_buses")),
                      "new_overloaded_branches": " ".join(new("overloaded_branches"))})
        deltas.append(d)

    for slack, commitment in CONFIGS:
        for r in plain.reps:
            run("intact_rep_hours", int(r["hour_index"]), (), slack, commitment, "plain",
                {"week": int(r["week"]), "role": r["role"]})
        for group, path, kinds in (("core10_network_calendar", CORE_CALENDAR, ("plain",)),
                                   ("core10_secure_calendar", SECURE_CALENDAR, ("secure", "plain"))):
            for week, branches in calendar_weeks(path).items():
                for role in roles:
                    for kind in kinds:
                        run_pair(f"{group}_{kind}", reps[(week, role)], branches, slack, commitment, kind,
                                 {"week": week, "role": role})
        for hour in pocket:
            for kind in ("plain", "secure"):
                run(f"pocket_hours_intact_{kind}", hour, (), slack, commitment, kind, {"week": hour // 168 + 1})
        print(f"done {slack}/{commitment} after {time.perf_counter() - started:.1f}s", flush=True)
    groups = {}
    for row in rows:
        groups.setdefault(f"{row['group']}|{row['slack_mode']}|{row['commitment']}", []).append(row)
    fields = ["group", "slack_mode", "commitment", "dispatch", "week", "role", "hour_index", "outages",
              "demand_mw", "committed_units", "converged", "max_solvable_scale", "nr_iterations",
              "loss_adjust_rounds", "loss_redispatch_infeasible", "losses_mw", "losses_pct_of_demand",
              "slack_pg_mw", "slack_dc_pg_mw", "slack_unit_available_mw", "slack_above_available",
              "slack_below_zero", "slack_qg_mvar", "vmin_pu", "vmin_bus", "vmax_pu", "vmax_bus",
              "buses_below_0p95", "buses_above_1p05", "low_voltage_buses", "high_voltage_buses",
              "max_loading_pct", "max_loading_branch", "max_flow_mva", "branches_over_cont",
              "overloaded_branches", "branches_over_lte", "max_dc_loading_pct", "max_abs_ac_minus_dc_mw",
              "pv_to_pq_switches", "q_limits_settled", "max_wrong_side_v_pu", "switched_buses", "ac_clean"]
    write_csv(output / "cases.csv", [{k: r.get(k, "") for k in fields} for r in rows], fields)
    dfields = ["group", "slack_mode", "commitment", "week", "role", "hour_index", "outages",
               "calendar_converged", "intact_converged", "new_nonconvergence", "cured_nonconvergence",
               "delta_losses_mw", "delta_vmin_pu", "delta_vmax_pu", "delta_max_loading_pct",
               "new_low_voltage_buses", "new_high_voltage_buses", "new_overloaded_branches"]
    write_csv(output / "calendar_vs_intact.csv", [{k: d.get(k, "") for k in dfields} for d in deltas], dfields)
    delta_groups = {}
    for d in deltas:
        delta_groups.setdefault(f"{d['group']}|{d['slack_mode']}|{d['commitment']}", []).append(d)
    summary = {
        "scope": "AC Newton-Raphson power flow at DC dispatch setpoints; representative hours (min/median/peak "
                 "net load) of each week with planned outages, every representative hour of the intact network, "
                 "and the 20 pocket hours on the intact network",
        "hours": "hour_index 0-8735, source-local time (no DST), hour 0 = 2020-01-01T00:00",
        "primary_configuration": "single|dispatched",
        "conventions": {
            "branch_model": "pi model, R, X, total charging B, off-nominal tap on the from side (source branch.csv)",
            "reactive_load": "constant power factor per bus: Q_d = P_d * MVAR Load / MW Load (bus.csv)",
            "commitment_dispatched": "units with DC output > 1e-6 MW, plus the three synchronous condensers",
            "commitment_all_available": "also every unit with availability > 0 this hour, at its DC output (optimistic)",
            "voltage_control": "PV at source generator setpoints inside summed Q limits; PV->PQ at a limit, PQ->PV back-switching when V is on the wrong side of the setpoint",
            "slack_single": "bus 113 (source Ref) takes all losses",
            "slack_loss_adjusted": "DC dispatch (ordinary or preventive N-1) re-solved with AC branch losses as nodal "
                                   "demand, half per end, until bus 113 is within 1 MW of its DC setpoint",
            "hvdc": "DC1 fixed lossless P injections from the DC dispatch, no converter Q",
            "limits": {"voltage_pu": [V_MIN, V_MAX], "branch": "max(|S_from|,|S_to|) vs continuous rating (MVA)"},
            "nr": "polar Newton-Raphson, tolerance 1e-8 pu, DC-angle warm start then flat start, step halving",
            "nonconvergence_diagnostic": "max_solvable_scale = largest uniform scale of load, generation and HVDC "
                                         "that converges (bisection, 12 steps)",
            "secure_dispatch": "preventive DC N-1 with the four default exceptions (B11, C11, B12-1, B13-2)",
        },
        "source_case_validation": validation,
        "calendars": {"core10_network_calendar": calendar_weeks(CORE_CALENDAR),
                      "core10_secure_calendar": calendar_weeks(SECURE_CALENDAR)},
        "pocket_hours": pocket,
        "groups": {k: summarize(v) for k, v in groups.items()},
        "calendar_vs_intact": {k: summarize_deltas(v) for k, v in delta_groups.items()},
        "table": None,
        "runtime_seconds": time.perf_counter() - started,
    }
    summary["table"] = build_table(summary["groups"], summary["calendar_vs_intact"])
    write_json(output / "summary.json", summary)
    return summary


if __name__ == "__main__":
    s = main()
    print(json.dumps(s["source_case_validation"]))
    for k, v in s["groups"].items():
        print(k, json.dumps(v))
    for k, v in s["calendar_vs_intact"].items():
        print("DELTA", k, json.dumps(v))
    print("runtime_seconds", round(s["runtime_seconds"], 1))
