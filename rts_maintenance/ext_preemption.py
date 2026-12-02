"""Preemptive variant of the weekly configuration model (extension "preemption").

Every job with p_j >= 2 may run in at most two blocks inside its window. The weekly set
variables z_tS and (C1)-(C2) of ConfigurationModel stay; the start rows (S1)-(S2) are
replaced by per-week activity binaries y_jt with a block count. A split costs a setup
penalty sigma (USD) and, optionally, one extra crew-week during which the branch stays out.

Run:  python -m rts_maintenance.ext_preemption [--full-hour-core | --full-hour --instances ...] [--summarize]
"""
import argparse
import json
import time
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .configuration import ConfigurationModel
from .io import write_csv, write_json

OUT = Path("results/extensions/preemption")
NARROW = [f"s{s}_j10_k{k}_narrow" for s in (42, 43, 44) for k in (2, 1)]
SIGMAS = (0, 5000, 20000)
TIE_BREAK_USD = 1.0  # per split; keeps zero-gain splits out of the optimum, excluded from reported costs


def build(name, full_hour=False, processed="data/processed"):
    instance = Path("data/instances") / name
    screening = Path("data/screening") / ("core10" if name == "s42_j10_k2_narrow" else name)
    return ConfigurationModel(instance, processed, screening, full_hour_pricing=full_hour)


def solve_preemptive(model, sigma, extra_week=False, max_blocks=2, time_limit=300):
    """Variables: z_tS (continuous), y_jt, u_jt (block-start), w_j (split flag), all binary except z.

    (C1) sum_S z_tS = 1
    (C2) y_jt = sum_{S containing j} z_tS
    (R1) sum_t y_jt = p_j + e*w_j
    (R2) u_jt <= y_jt, u_jt <= 1 - y_j,t-1, u_jt >= y_jt - y_j,t-1
    (R3) sum_t u_jt = 1 + w_j,  w_j = 0 if p_j = 1,  and w_j <= max_blocks - 1
    min  sum_tS [Q_t(S) - Q_t(0)] z_tS + (sigma + tie) sum_j w_j
    """
    jobs, weeks, cfgs = model.jobs, model.weeks, model.configurations
    nj, nw, nz = len(jobs), len(weeks), len(cfgs)
    pos = model.week_position
    z0 = 0
    y0 = nz
    u0 = y0 + nj * nw
    w0 = u0 + nj * nw
    n = w0 + nj
    yi = lambda j, t: y0 + j * nw + pos[t]
    ui = lambda j, t: u0 + j * nw + pos[t]
    obj = np.zeros(n)
    lo, hi = np.zeros(n), np.ones(n)
    integrality = np.zeros(n, dtype=np.int32)
    integrality[y0:] = 1
    for k, c in enumerate(cfgs):
        obj[z0 + k] = c["incremental_usd"] / model.scale
    rows = []  # (entries, lower, upper)
    for t in weeks:
        rows.append(([(z0 + k, 1) for k, c in enumerate(cfgs) if c["week"] == t], 1, 1))  # C1
        for j in range(nj):
            rows.append(([(yi(j, t), 1)] + [(z0 + k, -1) for k, c in enumerate(cfgs) if c["week"] == t and j in c["jobs"]], 0, 0))  # C2
    for j, job in enumerate(jobs):
        p = job["duration_weeks"]
        for t in weeks:
            if not model.active_starts[(j, t)]:
                hi[yi(j, t)] = 0
        splittable = p >= 2 and max_blocks >= 2
        if not splittable:
            hi[w0 + j] = 0
        obj[w0 + j] = (sigma + TIE_BREAK_USD) / model.scale
        rows.append(([(yi(j, t), 1) for t in weeks] + ([(w0 + j, -1)] if extra_week else []), p, p))  # R1
        for t in weeks:
            prev = [(yi(j, t - 1), 1)] if (t - 1) in pos else []
            rows.append(([(ui(j, t), -1), (yi(j, t), 1)] + [(c, -v) for c, v in prev], -np.inf, 0))   # u >= y - y_prev
            rows.append(([(ui(j, t), 1), (yi(j, t), -1)], -np.inf, 0))                                 # u <= y
            rows.append(([(ui(j, t), 1)] + [(c, v) for c, v in prev], -np.inf, 1))                     # u <= 1 - y_prev
        rows.append(([(ui(j, t), 1) for t in weeks] + [(w0 + j, -1)], 1, 1))                           # R3
    i, c, v, lb, ub = [], [], [], [], []
    for r, (entries, lower, upper) in enumerate(rows):
        for col, val in entries:
            i.append(r), c.append(col), v.append(float(val))
        lb.append(lower), ub.append(upper)
    A = coo_matrix((v, (i, c)), shape=(len(rows), n)).tocsc()
    started = time.perf_counter()
    res = milp(obj, integrality=integrality, bounds=Bounds(lo, hi), constraints=LinearConstraint(A, lb, ub),
               options={"time_limit": float(time_limit), "mip_rel_gap": 1e-9})
    seconds = time.perf_counter() - started
    if res.x is None:
        return {"status": int(res.status), "message": res.message}, None
    x = res.x
    week_sets = {}
    for t in weeks:
        chosen = [k for k, cf in enumerate(cfgs) if cf["week"] == t and x[z0 + k] > 0.5]
        if len(chosen) != 1:
            raise RuntimeError(f"week {t}: z is not a single configuration")
        week_sets[t] = tuple(cfgs[chosen[0]]["branches"])
    activity = {jobs[j]["job_id"]: [t for t in weeks if x[yi(j, t)] > 0.5] for j in range(nj)}
    split_flags = {jobs[j]["job_id"]: int(round(x[w0 + j])) for j in range(nj)}
    report = {"status": int(res.status), "gap": getattr(res, "mip_gap", None), "solve_seconds": seconds,
              "objective_usd_with_tiebreak": float(res.fun * model.scale),
              "milp_vars": n, "milp_rows": len(rows),
              "config_cost_usd": float(sum(cfgs[k]["incremental_usd"] * x[z0 + k] for k in range(nz)))}
    return report, {"week_sets": week_sets, "activity": activity, "split_flags": split_flags}


def blocks(weeks_active):
    out, start, prev = [], None, None
    for t in sorted(weeks_active):
        if start is None:
            start = prev = t
        elif t == prev + 1:
            prev = t
        else:
            out.append((start, prev))
            start = prev = t
    if start is not None:
        out.append((start, prev))
    return out


def check_split_calendar(model, activity, extra_week):
    """Independent feasibility audit of a calendar given as {job_id: [active weeks]}."""
    split = 0
    for job in model.jobs:
        act = activity[job["job_id"]]
        b = blocks(act)
        p = job["duration_weeks"]
        assert len(b) <= (2 if p >= 2 else 1), (job["job_id"], b)
        extra = len(act) - p
        assert extra in ((0, 1) if extra_week else (0,)), (job["job_id"], act)
        assert all(job["release_week"] <= t <= job["deadline_week"] for t in act), (job["job_id"], act)
        if len(b) == 2:
            split += 1
            assert extra == (1 if extra_week else 0)
        else:
            assert extra == 0
    for t in range(1, 53):
        on = [j for j in model.jobs if t in activity[j["job_id"]]]
        use = Counter()
        for j in on:
            use[j["crew_area"]] += j["crew_demand"]
        for area, value in use.items():
            assert value <= model.crews[(area, t)], ("crew", t, area)
        ids = {j["job_id"] for j in on}
        for pair in model.conflicts:
            assert not (pair["job_1"] in ids and pair["job_2"] in ids), ("conflict", t, pair)
    return split


def replay(model, week_sets, progress=False):
    """Full-year replay of a calendar given as {week: active branch tuple}, priced on all 8,736 hours.

    Weeks with no outage cost exactly their intact baseline, so their increment is 0 by identity.
    Dispatch results are cached on (hour, outage set); every other hour is solved as an independent LP.
    """
    total, shed, weekly = 0.0, 0.0, {}
    for t in range(1, 53):
        active = tuple(week_sets.get(t, ()))
        inc = 0.0
        if active:
            for hour in range((t - 1) * 168, min(t * 168, len(model.d.demand))):
                out = model.dispatch(hour, active)
                base = model.baseline_dispatch(hour)
                inc += out["objective_usd_per_hour"] - base["objective_usd_per_hour"]
                shed += out["shed_mw"]
        weekly[t] = inc
        total += inc
        if progress and active:
            print(f"  replayed week {t}", flush=True)
    return {"incremental_cost_usd": total, "shed_mwh": shed, "weekly": weekly}


def nonpreemptive_sets(model, starts):
    return {t: tuple(j["branch_id"] for j in model.jobs
                     if starts[j["job_id"]] <= t < starts[j["job_id"]] + j["duration_weeks"]) for t in range(1, 53)}


def run_instance(name, full_hour=False, sigmas=SIGMAS, out=OUT, time_limit=300):
    t0 = time.perf_counter()
    model = build(name, full_hour)
    pricing_seconds = time.perf_counter() - t0
    # Non-preemptive reference from the unmodified model.
    report_np, starts = model.solve(time_limit=time_limit)
    np_objective = report_np["incumbent_incremental_usd"]
    ev = model.evaluate(starts, full_hours=True)
    np_sets = nonpreemptive_sets(model, starts)
    mine = replay(model, np_sets)
    if abs(mine["incremental_cost_usd"] - ev["incremental_cost_usd"]) > 0.05:
        raise RuntimeError(f"{name}: split-calendar replay disagrees with evaluate() on the intact calendar")
    # The preemptive MILP with at most one block must reproduce the non-preemptive optimum.
    rep1, sol1 = solve_preemptive(model, 0, False, max_blocks=1, time_limit=time_limit)
    if abs(sol1_cost(rep1) - np_objective) > 0.05:
        raise RuntimeError(f"{name}: one-block MILP {sol1_cost(rep1)} differs from solve() {np_objective}")
    result = {"instance": name, "full_hour_pricing": full_hour, "configurations": len(model.configurations),
              "pricing_seconds": pricing_seconds, "nonpreemptive": {
                  "objective_usd": np_objective, "calendar": starts, "mip_status": report_np["status"],
                  "full_year_usd": ev["incremental_cost_usd"], "replay_check_usd": mine["incremental_cost_usd"]},
              "runs": []}
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for extra in (False, True):
        for sigma in sigmas:
            rep, sol = solve_preemptive(model, sigma, extra, time_limit=time_limit)
            if sol is None:
                result["runs"].append({"sigma_usd": sigma, "extra_week": extra, "status": rep})
                continue
            nsplit = check_split_calendar(model, sol["activity"], extra)
            full = replay(model, sol["week_sets"])
            if full["shed_mwh"] > 1e-6:
                raise RuntimeError("shedding in replay")
            setup = sigma * nsplit
            row = {"sigma_usd": sigma, "extra_week": extra, "status": rep["status"], "gap": rep["gap"],
                   "solve_seconds": rep["solve_seconds"], "split_jobs": nsplit,
                   "split_job_ids": [j for j, b in sol["activity"].items() if len(blocks(b)) == 2],
                   "blocks": {j: blocks(b) for j, b in sol["activity"].items()},
                   "model_operating_usd": rep["config_cost_usd"],
                   "model_net_usd": rep["config_cost_usd"] + setup,
                   "full_year_operating_usd": full["incremental_cost_usd"],
                   "setup_usd": setup,
                   "full_year_net_usd": full["incremental_cost_usd"] + setup,
                   "value_model_usd": np_objective - (rep["config_cost_usd"] + setup),
                   "value_full_year_net_usd": ev["incremental_cost_usd"] - (full["incremental_cost_usd"] + setup),
                   "value_full_year_gross_usd": ev["incremental_cost_usd"] - full["incremental_cost_usd"]}
            result["runs"].append(row)
            print(name, json.dumps({k: (round(v, 1) if isinstance(v, float) else v) for k, v in row.items()
                                    if k not in ("blocks", "split_job_ids")}), flush=True)
            write_csv(out / f"{name}{'_fullhour' if full_hour else ''}_sigma{sigma}_extra{int(extra)}_calendar.csv",
                      [{"job_id": j, "blocks": ";".join(f"{a}-{b}" for a, b in blocks(w)),
                        "active_weeks": " ".join(map(str, w)), "split": int(len(blocks(w)) == 2)}
                       for j, w in sol["activity"].items()])
    result["total_seconds"] = time.perf_counter() - t0
    write_json(out / f"{name}{'_fullhour' if full_hour else ''}.json", result)
    return result


def sol1_cost(report):
    return report["config_cost_usd"]


def summarize(out=OUT):
    """Collect the per-instance JSON files into summary.json (every number in the report table)."""
    out = Path(out)
    rows = []
    for name in NARROW:
        path = out / f"{name}.json"
        if path.exists():
            rows.append(json.loads(path.read_text()))
    for name in NARROW:
        path = out / f"{name}_fullhour.json"
        if path.exists():
            rows.append(json.loads(path.read_text()))
    keep = ("sigma_usd", "extra_week", "split_jobs", "split_job_ids", "blocks", "model_operating_usd", "model_net_usd",
            "full_year_operating_usd", "setup_usd", "full_year_net_usd", "value_model_usd",
            "value_full_year_net_usd", "value_full_year_gross_usd", "status", "gap")
    summary = {"note": "USD above the intact network. 'model' = pricing basis of the MILP (3 representative hours "
                       "per week, or all 8,736 hours when full_hour_pricing is true); 'full_year' = replay on all "
                       "8,736 hours. value = non-preemptive minus preemptive (setup penalties included in net).",
               "sigmas_usd": list(SIGMAS), "rows": []}
    for r in rows:
        summary["rows"].append({"instance": r["instance"], "full_hour_pricing": r["full_hour_pricing"],
                                "configurations": r["configurations"], "pricing_seconds": r["pricing_seconds"],
                                "nonpreemptive": r["nonpreemptive"],
                                "runs": [{k: v for k, v in run.items() if k in keep} for run in r["runs"]]})
    write_json(out / "summary.json", summary)
    (out / "table_rows.tex").write_text(table_rows(summary))
    return summary


def _usd(v):
    v = int(round(v))
    return ("$-$" if v < 0 else "") + f"{abs(v):,}".replace(",", "{,}")


def table_rows(summary):
    """LaTeX rows of the results table: full-year net value of preemption, with split-job counts."""
    lines = []
    for extra, label in ((False, "No extra crew-week"), (True, "One extra crew-week per split")):
        lines.append(f"\\multicolumn{{6}}{{l}}{{\\emph{{{label}}}}}\\\\")
        for row in summary["rows"]:
            name = row["instance"].replace("_j10", "").replace("_narrow", "").replace("_", " ")
            basis = "all hours" if row["full_hour_pricing"] else "rep. hours"
            cells = [name, basis, _usd(row["nonpreemptive"]["full_year_usd"])]
            for sigma in SIGMAS:
                run = next(r for r in row["runs"] if r["sigma_usd"] == sigma and r["extra_week"] == extra)
                cells.append(f"{run['split_jobs']} / {_usd(run['value_full_year_net_usd'])}")
            lines.append(" & ".join(cells) + "\\\\")
        lines.append("\\midrule" if not extra else "")
    return "\n".join(l for l in lines if l) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--instances", nargs="*", default=NARROW)
    ap.add_argument("--full-hour-core", action="store_true")
    ap.add_argument("--full-hour", action="store_true", help="price --instances on all 8,736 hours")
    ap.add_argument("--summarize", action="store_true")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    if args.summarize:
        summarize(args.out)
        return
    rows = []
    if args.full_hour_core:
        rows.append(run_instance("s42_j10_k2_narrow", True, out=args.out))
    else:
        for name in args.instances:
            rows.append(run_instance(name, args.full_hour, out=args.out))


if __name__ == "__main__":
    main()
