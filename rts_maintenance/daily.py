"""Exact daily feasibility classifier for random maintenance workloads.

Logic-based Benders. A start-day MILP (windows, crews) proposes a calendar. The
preventive N-1 dispatch then checks every hour of every day under that day's
outage set. A failing (outage set, day) pair becomes an exact-set no-good cut:
"the active set on day t is not exactly S". The cut assumes no monotonicity,
because removing a branch can relieve or create overloads in DC flow.

Capacity cuts add monotone knowledge up front. For a connected bus group C
whose boundary lines R remain in service, any preventive dispatch imports at
most min(sum R, min over non-excepted k in R of sum R minus k) plus HVDC, because
injections stay fixed across contingencies and every surviving line keeps its
rating. Removing more lines only lowers that bound, so "these planned outages
together fail on day t" holds for every superset. A bridge with zero allowed
flow is the special case R = {k}.

Master infeasible proves that no calendar exists. A calendar whose 8,736 hours
all pass is a full-hour witness. A workload that exhausts its time budget is
reported as unresolved, never guessed.
"""
import itertools
import json
import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .experiments import sample_jobs
from .io import digest
from .security import SecurityDispatch

_STATE = {}


def infeasible(dispatch, hour, outages):
    try:
        dispatch.solve(hour, outages)
    except RuntimeError as exc:
        if "infeasible" in str(exc).lower():
            return True
        raise
    return False


def _init_dispatch(processed, exceptions, cache_size, rating="continuous"):
    _STATE["d"] = SecurityDispatch(processed, cache_size=cache_size, contingency_exceptions=exceptions,
                                   post_contingency_rating=rating)


def _single_task(branch, horizon_hours):
    d = _STATE["d"]
    outages = () if branch == "" else (branch,)
    return branch, [h for h in range(horizon_hours) if infeasible(d, h, outages)]


def single_outage_table(processed, exceptions, horizon_days, workers, cache, rating="continuous"):
    """Infeasible hours of the intact network ("") and of every one-branch planned outage."""
    cache = Path(cache)
    manifest = digest(Path(processed) / "manifest.json")
    if cache.exists():
        stored = json.loads(cache.read_text())
        if (stored["contingency_exceptions"] == sorted(exceptions) and stored["horizon_days"] == horizon_days
                and stored["processed_manifest_sha256"] == manifest
                and stored.get("post_contingency_rating", "continuous") == rating):
            return stored
    started = time.perf_counter()
    ids = [""] + [b["branch_id"] for b in SecurityDispatch(processed, contingency_exceptions=exceptions).branches]
    with ProcessPoolExecutor(workers, initializer=_init_dispatch, initargs=(processed, exceptions, 4, rating)) as pool:
        bad = dict(pool.map(_single_task, ids, [horizon_days * 24] * len(ids)))
    table = {"contingency_exceptions": sorted(exceptions), "horizon_days": horizon_days,
             "post_contingency_rating": rating,
             "processed_manifest_sha256": manifest, "lp_checks": len(ids) * horizon_days * 24,
             "elapsed_seconds": time.perf_counter() - started,
             "infeasible_hours": {k: bad[k] for k in ids}}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(table, indent=1))
    return table


def capacity_cuts(dispatch, horizon_days, max_buses=9, max_cut=4):
    """Map each minimal planned-outage set U to the days a capacity cut proves it infeasible."""
    hours = horizon_days * 24
    neighbors = {n: set() for n in range(dispatch.nn)}
    for b in dispatch.branches:
        i, j = int(b["from_index"]), int(b["to_index"])
        neighbors[i].add(j)
        neighbors[j].add(i)
    groups, frontier = set(), {frozenset([n]) for n in range(dispatch.nn)}
    for size in range(1, max_buses + 1):
        groups |= frontier
        if size < max_buses:
            frontier = {c | {m} for c in frontier for n in c for m in neighbors[n] if m not in c}
    rating = {b["branch_id"]: float(b["rating_mw"]) for b in dispatch.branches}
    post = dict(rating)  # post-contingency limits; continuous unless the dispatch says otherwise
    post.update(zip(getattr(dispatch, "ids", ()), (float(r) for r in getattr(dispatch, "ratings", ()))))
    gen_bus = np.array([int(g["bus_index"]) for g in dispatch.generators])
    excepted = dispatch.contingency_exceptions
    found = {}
    for group in groups:
        boundary = [b["branch_id"] for b in dispatch.branches
                    if (int(b["from_index"]) in group) != (int(b["to_index"]) in group)]
        if len(boundary) > max_cut:
            continue
        idx = sorted(group)
        hvdc = sum(float(l["capacity_mw"]) for l in dispatch.dc
                   if (int(l["from_index"]) in group) != (int(l["to_index"]) in group))
        need = dispatch.demand[:hours, idx].sum(axis=1) - dispatch.capacity[:hours, np.isin(gen_bus, idx)].sum(axis=1)
        for r in range(len(boundary) + 1):
            for planned in itertools.combinations(boundary, r):
                remaining = [t for t in boundary if t not in planned]
                bound = min([sum(rating[t] for t in remaining)] + [sum(post[t] for t in remaining if t != k)
                             for k in remaining if k not in excepted]) + hvdc
                bad = np.flatnonzero(need - bound > 1e-6)
                if len(bad):
                    found.setdefault(frozenset(planned), set()).update(bad.tolist())
    # Keep only hours not already proven by a proper subset, then convert to days.
    minimal = {}
    for key in sorted(found, key=len):
        covered = set().union(*(found[k] for k in minimal if k < key)) if minimal else set()
        left = found[key] - covered
        if left:
            minimal[key] = left
    return minimal


class DailyClassifier:
    def __init__(self, dispatch, table, horizon_days, crews, time_limit, cuts=None, memo_limit=2_000_000):
        self.d, self.horizon, self.crews, self.time_limit = dispatch, horizon_days, crews, time_limit
        self.bad1 = {k: {h // 24 + 1 for h in v} for k, v in table["infeasible_hours"].items()}
        cuts = cuts or {}
        for key, hours in cuts.items():
            # The LP table is the ground truth for single outages; a cut that
            # claims an LP-feasible hour would be a bug, so refuse to run.
            if len(key) == 0 or (len(key) == 1 and not set(hours) <= set(table["infeasible_hours"][next(iter(key))])):
                raise RuntimeError(f"Capacity cut for {sorted(key)} contradicts the LP table")
        self.cuts = {k: sorted({h // 24 + 1 for h in v}) for k, v in cuts.items() if len(k) >= 2}
        self.single_cut_hours = {next(iter(k)): v for k, v in cuts.items() if len(k) == 1}
        load = dispatch.demand[:horizon_days * 24].sum(axis=1).reshape(horizon_days, 24)
        self.order = np.argsort(-load, axis=1)  # peak hour of each day first
        self.memo, self.memo_limit = {}, memo_limit

    def _remember(self, key, value):
        if len(self.memo) >= self.memo_limit:
            self.memo.clear()
        self.memo[key] = value

    def day_feasible(self, outages, day):
        if len(outages) <= 1:
            return day not in self.bad1[next(iter(outages), "")]
        key = (outages, day)
        if key not in self.memo:
            base = (day - 1) * 24
            self._remember(key, not any(infeasible(self.d, base + int(h), outages) for h in self.order[day - 1]))
        return self.memo[key]

    def proven_infeasible(self, outages, day):
        """Cheap probe at the day's peak hour. True is a proof; False proves nothing."""
        if len(outages) <= 1:
            return not self.day_feasible(outages, day)
        key = (outages, day)
        if key in self.memo:
            return not self.memo[key]
        if infeasible(self.d, (day - 1) * 24 + int(self.order[day - 1][0]), outages):
            self._remember(key, False)
            return True
        return False

    def classify(self, jobs):
        started, lps = time.perf_counter(), self.d.lp_solves
        result = {"status": "infeasible", "reason": "duration_exceeds_window", "iterations": 0, "network_cuts": 0}
        if self.bad1[""]:
            result["reason"] = "intact_network_insecure"
        if any(not j["duration_fits_window"] for j in jobs) or self.bad1[""]:
            return result | {"lp_solves": 0, "seconds": time.perf_counter() - started}
        n, horizon = len(jobs), self.horizon
        rel = [j["release_day"] for j in jobs]
        dur = [j["duration_days"] for j in jobs]
        last = [j["deadline_day"] - j["duration_days"] + 1 for j in jobs]
        branch = [j["branch_id"] for j in jobs]
        offset = np.cumsum([0] + [last[j] - rel[j] + 1 for j in range(n)])
        nx = int(offset[-1])

        def act(j, t):  # columns of x whose start covers day t
            lo, hi = max(rel[j], t - dur[j] + 1), min(last[j], t)
            return range(offset[j] + lo - rel[j], offset[j] + hi - rel[j] + 1) if lo <= hi else range(0)

        possible = {t: [j for j in range(n) if rel[j] <= t <= jobs[j]["deadline_day"]] for t in range(1, horizon + 1)}
        rows, cols, vals, ub = [], [], [], []

        def add_row(terms, upper):
            r = len(ub)
            for j, sign in terms:
                for c in act(j, t_row[0]):
                    rows.append(r)
                    cols.append(c)
                    vals.append(sign)
            ub.append(upper)

        t_row = [0]
        concurrency = [t for t in range(1, horizon + 1) if len(possible[t]) >= 2]
        for t in range(1, horizon + 1):
            t_row[0] = t
            for area in {jobs[j]["crew_area"] for j in possible[t]}:
                members = [j for j in possible[t] if jobs[j]["crew_area"] == area]
                if len(members) > self.crews:
                    add_row([(j, 1) for j in members], self.crews)
        crew_rows = len(ub)

        def crew_constraint():
            if not crew_rows:
                return []
            keep = [i for i, r in enumerate(rows) if r < crew_rows]
            a = coo_matrix(([vals[i] for i in keep], ([rows[i] for i in keep], [cols[i] for i in keep])),
                           shape=(crew_rows, nx))
            return [LinearConstraint(a.tocsr(), -np.inf, np.array(ub[:crew_rows], dtype=float))]
        # Spread jobs (w_t >= active - 1) so most days carry small, cached outage sets.
        for k, t in enumerate(concurrency):
            t_row[0] = t
            add_row([(j, 1) for j in possible[t]], 1)
            rows.append(len(ub) - 1)
            cols.append(nx + k)
            vals.append(-1)
        cost = np.zeros(nx + len(concurrency))
        cost[nx:] = 1
        for j in range(n):
            bad = self.bad1[branch[j]]
            for s in range(rel[j], last[j] + 1):
                cost[offset[j] + s - rel[j]] = 20 * sum(t in bad for t in range(s, s + dur[j]))
        upper = np.r_[np.ones(nx), np.full(len(concurrency), np.inf)]
        # A single-branch capacity cut is monotone, so the job may not be active on
        # those days in any calendar. Single-outage LP failures without a cut
        # (pure thermal limits) stay lazy exact-set cuts.
        monotone = 0
        for j in range(n):
            proven = {h // 24 + 1 for h in self.single_cut_hours.get(branch[j], ())}
            for s in range(rel[j], last[j] + 1):
                if any(t in proven for t in range(s, s + dur[j])):
                    upper[offset[j] + s - rel[j]] = 0
                    monotone += 1
        if any(upper[offset[j]:offset[j + 1]].max() == 0 for j in range(n)):
            return result | {"reason": "capacity_cut_blocks_every_start_of_a_job", "lp_solves": 0,
                             "seconds": time.perf_counter() - started}
        index = {b: j for j, b in enumerate(branch)}
        for key, days in self.cuts.items():
            if key <= index.keys():
                members = [index[b] for b in key]
                for t in days:
                    if all(rel[j] <= t <= jobs[j]["deadline_day"] for j in members):
                        t_row[0] = t
                        add_row([(j, 1) for j in members], len(members) - 1)
                        monotone += 1
        integrality = np.r_[np.ones(nx), np.zeros(len(concurrency))]
        bounds = Bounds(np.zeros(nx + len(concurrency)), upper)
        one = coo_matrix((np.ones(nx), (np.repeat(np.arange(n), np.diff(offset)), np.arange(nx))),
                         shape=(n, nx + len(concurrency)))
        added = set()
        while True:
            remaining = self.time_limit - (time.perf_counter() - started)
            if remaining <= 1:
                return result | {"status": "unresolved", "reason": "time_limit",
                                 "lp_solves": self.d.lp_solves - lps, "seconds": time.perf_counter() - started}
            constraints = [LinearConstraint(one, 1, 1)]
            if ub:
                a = coo_matrix((vals, (rows, cols)), shape=(len(ub), nx + len(concurrency))).tocsr()
                constraints.append(LinearConstraint(a, -np.inf, np.array(ub, dtype=float)))
            res = milp(cost, integrality=integrality, bounds=bounds, constraints=constraints,
                       options={"time_limit": min(remaining, 120), "mip_rel_gap": 0.5, "disp": False})
            result["iterations"] += 1
            if res.status == 2:
                reason = "no_calendar_meets_windows_and_crews"
                if added or monotone:
                    # Re-solve without network cuts to attribute the infeasibility.
                    plain = milp(np.zeros(nx), integrality=np.ones(nx), bounds=Bounds(0, 1),
                                 constraints=[LinearConstraint(one.tocsr()[:, :nx], 1, 1)] + crew_constraint(),
                                 options={"time_limit": 120, "disp": False})
                    if plain.status != 2:
                        reason = "network_cuts_exclude_every_calendar"
                return result | {"reason": reason, "monotone_cuts": monotone, "lp_solves": self.d.lp_solves - lps,
                                 "seconds": time.perf_counter() - started}
            if res.x is None:
                if res.status == 1:
                    continue
                raise RuntimeError(f"Master MILP failed: {res.message}")
            starts = [rel[j] + int(np.argmax(res.x[offset[j]:offset[j + 1]])) for j in range(n)]
            active = {t: [j for j in range(n) if starts[j] <= t < starts[j] + dur[j]] for t in range(1, horizon + 1)}
            for t, members in active.items():
                for area in {jobs[j]["crew_area"] for j in members}:
                    if sum(jobs[j]["crew_area"] == area for j in members) > self.crews:
                        raise RuntimeError("Master returned a crew-infeasible calendar")
            failures = [(tuple(m), t) for t, m in active.items()
                        if not self.day_feasible(frozenset(branch[j] for j in m), t)]
            if not failures:
                return {"status": "feasible", "reason": "full_hour_witness_calendar",
                        "iterations": result["iterations"], "network_cuts": len(added), "monotone_cuts": monotone,
                        "lp_solves": self.d.lp_solves - lps, "seconds": time.perf_counter() - started,
                        "starts": starts}
            new = set(failures)
            for members, _ in {m: None for m, _ in failures}.items():
                outages = frozenset(branch[j] for j in members)
                lo = max(rel[j] for j in members)
                hi = min(jobs[j]["deadline_day"] for j in members)
                new.update((members, t) for t in range(lo, hi + 1) if self.proven_infeasible(outages, t))
            for members, t in new - added:
                t_row[0] = t
                inside = set(members)
                add_row([(j, 1 if j in inside else -1) for j in possible[t]], len(inside) - 1)
            added |= new


def _init_classifier(processed, exceptions, table, horizon_days, crews, time_limit, cuts, rating="continuous"):
    d = SecurityDispatch(processed, cache_size=1024, contingency_exceptions=exceptions, post_contingency_rating=rating)
    _STATE["d"] = d
    _STATE["c"] = DailyClassifier(d, table, horizon_days, crews, time_limit, cuts)


def _workload_task(mean, x, seed, job_counts, horizon_days, window_days):
    d, c = _STATE["d"], _STATE["c"]
    out = []
    for n in job_counts:
        jobs = sample_jobs(d.branches, n, mean, x, seed, horizon_days, window_days)
        try:
            record = c.classify(jobs)
        except RuntimeError as exc:
            record = {"status": "unresolved", "reason": "solver_error", "error": str(exc)}
        out.append({"n_jobs": n, "mean_duration_days": mean, "seasonal_percent": x, "seed": seed, **record})
    return out


def classify_sweep(settings, processed, output, cells, seeds, workers=None, time_limit=600):
    """Classify every (cell, seed) workload; resumable through workloads.jsonl."""
    path = Path(output)
    path.mkdir(parents=True, exist_ok=True)
    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    exceptions = sorted(settings["contingency_exceptions"])
    horizon, window = settings["horizon_days"], settings["seasonal_window_days"]
    rating = settings.get("post_contingency_rating", "continuous")
    table = single_outage_table(processed, exceptions, horizon, workers, path / "single_outage_infeasible_hours.json", rating)
    cuts = capacity_cuts(SecurityDispatch(processed, contingency_exceptions=exceptions, post_contingency_rating=rating), horizon)
    DailyClassifier(SecurityDispatch(processed, contingency_exceptions=exceptions, post_contingency_rating=rating), table, horizon,
                    settings["crews_per_area"], time_limit, cuts)  # validates cuts against the LP table
    (path / "capacity_cuts.json").write_text(json.dumps(
        [{"planned_outages": sorted(k), "infeasible_hours": len(v), "first_day": min(v) // 24 + 1,
          "last_day": max(v) // 24 + 1} for k, v in sorted(cuts.items(), key=lambda kv: (len(kv[0]), sorted(kv[0])))],
        indent=1))
    log, meta = path / "workloads.jsonl", path / "workloads_meta.json"
    # Resume only results produced by the same study, network policy and data.
    identity = {key: settings[key] for key in sorted(settings) if key not in ("status", "previous_completed_study")}
    identity["processed_manifest_sha256"] = table["processed_manifest_sha256"]
    if log.exists():
        if not meta.exists() or json.loads(meta.read_text()) != identity:
            raise ValueError(f"{log} came from a different study definition; choose a new --output")
    else:
        meta.write_text(json.dumps(identity, indent=1))
    done = {}
    if log.exists():
        for line in log.read_text().splitlines():
            r = json.loads(line)
            # Retry unresolved workloads, which may succeed with a longer time limit.
            if r["status"] != "unresolved":
                done[(r["n_jobs"], r["mean_duration_days"], r["seasonal_percent"], r["seed"])] = r
    groups = {}
    for n, mean, x in cells:
        for seed in seeds:
            if (n, mean, x, seed) not in done:
                groups.setdefault((mean, x, seed), []).append(n)
    tasks = sorted(groups.items(), key=lambda item: (-item[0][0], -item[0][1], item[0][2]))
    total, finished, started = len(cells) * len(seeds), len(done), time.perf_counter()
    printed = finished
    if tasks:
        with ProcessPoolExecutor(workers, initializer=_init_classifier,
                                 initargs=(processed, exceptions, table, horizon,
                                           settings["crews_per_area"], time_limit, cuts, rating)) as pool, log.open("a") as handle:
            futures = [pool.submit(_workload_task, mean, x, seed, sorted(ns), horizon, window)
                       for (mean, x, seed), ns in tasks]
            for future in as_completed(futures):
                for r in future.result():
                    done[(r["n_jobs"], r["mean_duration_days"], r["seasonal_percent"], r["seed"])] = r
                    handle.write(json.dumps(r, separators=(",", ":")) + "\n")
                handle.flush()
                if len(done) // 1000 > printed // 1000 or len(done) == total:
                    printed = len(done)
                    rate = (printed - finished) / max(time.perf_counter() - started, 1e-9)
                    print(f"Classified {printed:,}/{total:,} workloads ({rate:.1f}/s this session)", flush=True)
    return done, table
