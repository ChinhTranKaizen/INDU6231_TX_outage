"""Local search on the weekly-configuration table (extension ``local_search``).

The configuration table gives the exact joint dispatch cost Q_t(S) of every feasible weekly
active set S, so the cost of a calendar is the sum over weeks of one dictionary lookup.
A move is feasible only if every week it touches stays in the table, because the table
already drops crew-, conflict- and electrically infeasible sets.

Neighbourhoods (starts are changed inside each job's window):
  shift  move one job to any other start
  swap   exchange the starts of two jobs
  joint  move two jobs at once to any pair of new starts (contains swap)

Methods, each run from the EDD, separable-greedy and network-greedy calendars:
  descent    first-improvement descent over shift, swap, joint until none improves
  SA         simulated annealing (fixed seed, iteration budget with a wall-clock cap),
             followed by descent on the best calendar it saw ("SA+LS")

Reproduce: ``python -m rts_maintenance.ext_local_search rep`` (core 10/20/30, representative-hour
tables), ``... full`` (core 10, full-hour table, about 98k LPs) and ``... grid`` (descent only on the
other eleven 10-job instances). Each writes a JSON file under results/extensions/local_search/.
``... summary`` then merges them into summary.json and table_rows.tex.
Every run also reports random-start descents and a neighbourhood ablation (shift, +swap, +joint).
"""
import json
import math
import random
import sys
import time
from pathlib import Path

from .benchmarks import ensure_screening
from .configuration import ConfigurationModel
from .heuristics import RULES, _calendar_ok, construct
from .io import read_csv

EPS = 1e-7  # USD; below any meaningful improvement
OUT = Path("results/extensions/local_search")


class State:
    """Calendar as a list of start weeks with cached weekly active sets and table costs."""

    def __init__(self, oracle, starts):
        self.o = oracle
        self.starts = list(starts)
        sets = {t: set() for t in oracle.weeks}
        for i, s in enumerate(self.starts):
            for t in range(s, s + oracle.dur[i]):
                sets[t].add(i)
        self.act = {t: frozenset(v) for t, v in sets.items()}
        self.wc = {}
        self.total = 0.0
        self.feasible = True
        for t, a in self.act.items():
            v = oracle.table.get((t, a))
            if v is None:
                self.feasible = False
                v = float("nan")
            self.wc[t] = v
            self.total += v

    def delta(self, moves):
        """Cost change of the moves ((job, new_start), ...); None if a touched week is not in the table."""
        o, starts, act = self.o, self.starts, self.act
        touched = {}
        for i, new in moves:
            old = starts[i]
            for t in range(old, old + o.dur[i]):
                touched.setdefault(t, (set(), set()))[0].add(i)
            for t in range(new, new + o.dur[i]):
                touched.setdefault(t, (set(), set()))[1].add(i)
        d = 0.0
        table = o.table
        for t, (rem, add) in touched.items():
            if rem == add:
                continue
            v = table.get((t, (act[t] - rem) | add))
            if v is None:
                return None
            d += v - self.wc[t]
        return d

    def apply(self, moves):
        o = self.o
        touched = {}
        for i, new in moves:
            old = self.starts[i]
            for t in range(old, old + o.dur[i]):
                touched.setdefault(t, (set(), set()))[0].add(i)
            for t in range(new, new + o.dur[i]):
                touched.setdefault(t, (set(), set()))[1].add(i)
            self.starts[i] = new
        for t, (rem, add) in touched.items():
            if rem == add:
                continue
            self.act[t] = (self.act[t] - rem) | add
            v = o.table[(t, self.act[t])]
            self.total += v - self.wc[t]
            self.wc[t] = v

    def recompute(self):
        return sum(self.o.table[(t, a)] for t, a in self.act.items())


class TrackedTable(dict):
    """Table that records which (week, set) entries a search looks up."""

    def __init__(self, *args):
        super().__init__(*args)
        self.visited = set()

    def get(self, key, default=None):
        self.visited.add(key)
        return super().get(key, default)


class Oracle:
    def __init__(self, model, track=False):
        jobs = model.jobs
        self.n = len(jobs)
        self.dur = [j["duration_weeks"] for j in jobs]
        self.lo = [j["release_week"] for j in jobs]
        self.hi = [j["deadline_week"] - j["duration_weeks"] + 1 for j in jobs]
        self.weeks = list(model.weeks)
        entries = {(c["week"], frozenset(c["jobs"])): c["incremental_usd"] for c in model.configurations}
        self.table = TrackedTable(entries) if track else entries

    def window(self, i):
        return range(self.lo[i], self.hi[i] + 1)


def descent(state, rng, stats, neighbourhoods=("shift", "swap", "joint")):
    """First-improvement descent. Fills stats with the number of applied moves per neighbourhood."""
    o, n = state.o, state.o.n
    stats.setdefault("shift", 0), stats.setdefault("swap", 0), stats.setdefault("joint", 0)

    def shift_pass():
        found = 0
        order = list(range(n))
        rng.shuffle(order)
        for i in order:
            cands = [s for s in o.window(i) if s != state.starts[i]]
            rng.shuffle(cands)
            for s in cands:
                d = state.delta(((i, s),))
                if d is not None and d < -EPS:
                    state.apply(((i, s),))
                    stats["shift"] += 1
                    found += 1
                    break
        return found

    def swap_pass():
        found = 0
        pairs = [(i, j) for i in range(n) for j in range(i + 1, n)]
        rng.shuffle(pairs)
        for i, j in pairs:
            si, sj = state.starts[i], state.starts[j]
            if si == sj or not (o.lo[i] <= sj <= o.hi[i] and o.lo[j] <= si <= o.hi[j]):
                continue
            mv = ((i, sj), (j, si))
            d = state.delta(mv)
            if d is not None and d < -EPS:
                state.apply(mv)
                stats["swap"] += 1
                found += 1
        return found

    def joint_pass():
        found = 0
        pairs = [(i, j) for i in range(n) for j in range(i + 1, n)]
        rng.shuffle(pairs)
        for i, j in pairs:
            done = False
            for si in o.window(i):
                for sj in o.window(j):
                    if si == state.starts[i] or sj == state.starts[j]:
                        continue  # single-job moves are the shift neighbourhood
                    mv = ((i, si), (j, sj))
                    d = state.delta(mv)
                    if d is not None and d < -EPS:
                        state.apply(mv)
                        stats["joint"] += 1
                        found += 1
                        done = True
                        break
                if done:
                    break
        return found

    while True:
        passes = {"shift": shift_pass, "swap": swap_pass, "joint": joint_pass}
        if any(passes[name]() for name in neighbourhoods):
            continue
        return state


def anneal(state, rng, iterations, time_limit, stats):
    o, n = state.o, state.o.n
    # Initial temperature: median uphill delta of random feasible moves accepted with probability 1/2.
    ups = []
    for _ in range(600):
        i = rng.randrange(n)
        d = state.delta(((i, rng.choice(list(o.window(i)))),))
        if d is not None and d > EPS:
            ups.append(d)
    ups.sort()
    t0 = (ups[len(ups) // 2] if ups else 1.0) / math.log(2)
    t1 = t0 * 1e-3
    best, best_starts = state.total, list(state.starts)
    started = time.perf_counter()
    frac_time = 0.0
    accepted = it = 0
    for it in range(iterations):
        if it % 256 == 0:
            frac_time = (time.perf_counter() - started) / time_limit
            if frac_time >= 1.0:
                break
        frac = max(it / iterations, frac_time)
        temp = t0 * (t1 / t0) ** frac
        r = rng.random()
        if r < 0.55:
            i = rng.randrange(n)
            mv = ((i, rng.choice(list(o.window(i)))),)
            if mv[0][1] == state.starts[i]:
                continue
        else:
            i, j = rng.sample(range(n), 2)
            if r < 0.75:
                si, sj = state.starts[i], state.starts[j]
                if si == sj or not (o.lo[i] <= sj <= o.hi[i] and o.lo[j] <= si <= o.hi[j]):
                    continue
                mv = ((i, sj), (j, si))
            else:
                mv = ((i, rng.choice(list(o.window(i)))), (j, rng.choice(list(o.window(j)))))
        d = state.delta(mv)
        if d is None:
            continue
        if d <= 0 or rng.random() < math.exp(-d / temp):
            state.apply(mv)
            accepted += 1
            if state.total < best - EPS:
                best, best_starts = state.total, list(state.starts)
    stats.update(iterations=it + 1, accepted=accepted, t0=t0, t_end=t1)
    return State(o, best_starts)


def random_start(model, oracle, rng, tries=2000):
    """Random calendar that passes crew/conflict checks and whose weekly sets are all priced."""
    for _ in range(tries):
        order = list(range(oracle.n))
        rng.shuffle(order)
        active, starts = {}, [None] * oracle.n
        ok = True
        for i in order:
            cands = [s for s in oracle.window(i) if _calendar_ok(model, active, i, s)]
            if not cands:
                ok = False
                break
            s = rng.choice(cands)
            starts[i] = s
            for t in range(s, s + oracle.dur[i]):
                active.setdefault(t, set()).add(i)
        if ok and State(oracle, starts).feasible:
            return starts
    raise RuntimeError("no random feasible calendar found")


def to_dict(model, starts):
    return {j["job_id"]: int(s) for j, s in zip(model.jobs, starts)}


def run_instance(label, model, sep, optimum, replay, seed=42, sa_iterations=3_000_000, sa_seconds=10.0,
                 random_starts=20):
    oracle = Oracle(model)
    rows, calendars = [], {}
    for rule in RULES:
        d0, failed = construct(model, rule, sep)
        if d0 is None:
            rows.append({"instance": label, "start_rule": rule, "failed_job": failed})
            continue
        s0 = [d0[j["job_id"]] for j in model.jobs]
        base = State(oracle, s0)
        assert base.feasible, f"{rule} calendar leaves the table"
        row = {"instance": label, "start_rule": rule, "start_objective_usd": base.total,
               "start_gap_usd": base.total - optimum, "start_calendar": to_dict(model, s0)}
        # (a) first-improvement descent
        t = time.perf_counter()
        tracked = Oracle(model, track=True)
        st, stats = State(tracked, s0), {}
        descent(st, random.Random(seed), stats)
        row["descent"] = {"objective_usd": st.total, "gap_usd": st.total - optimum, "moves": dict(stats),
                          "moves_total": sum(stats.values()), "table_entries_visited": len(tracked.table.visited),
                          "table_entries_total": len(tracked.table), "seconds": time.perf_counter() - t,
                          "calendar": to_dict(model, st.starts), "table_check_usd": st.recompute()}
        best = None
        if sa_iterations:
            # (b) simulated annealing, then descent from its best calendar
            t = time.perf_counter()
            rng = random.Random(seed)
            sa_stats = {}
            best = anneal(State(oracle, s0), rng, sa_iterations, sa_seconds, sa_stats)
            sa_obj, sa_cal = best.total, to_dict(model, best.starts)
            ls_stats = {}
            descent(best, rng, ls_stats)
            row["sa"] = {"objective_usd": sa_obj, "gap_usd": sa_obj - optimum, "calendar": sa_cal, **sa_stats,
                         "after_descent_objective_usd": best.total, "after_descent_gap_usd": best.total - optimum,
                         "descent_moves": dict(ls_stats), "seconds": time.perf_counter() - t,
                         "after_descent_calendar": to_dict(model, best.starts), "table_check_usd": best.recompute()}
        for key, cal in (("start", row["start_calendar"]), ("descent", row["descent"]["calendar"]),
                         ("sa", row["sa"]["after_descent_calendar"] if best else row["descent"]["calendar"])):
            calendars[tuple(sorted(cal.items()))] = cal
        rows.append(row)
        print(f"{label} {rule}: start {base.total:,.0f} descent {st.total:,.0f} "
              f"SA+LS {best.total if best else float('nan'):,.0f} opt {optimum:,.0f}", flush=True)
    # robustness: descent from random feasible calendars
    rng = random.Random(seed + 1)
    t = time.perf_counter()
    finals = []
    for _ in range(random_starts):
        st = State(oracle, random_start(model, oracle, rng))
        start_obj = st.total
        descent(st, rng, {})
        finals.append((start_obj, st.total, to_dict(model, st.starts)))
        calendars[tuple(sorted(finals[-1][2].items()))] = finals[-1][2]
    gaps = [f[1] - optimum for f in finals]
    robust = {"runs": random_starts, "seconds": time.perf_counter() - t,
              "mean_start_gap_usd": sum(f[0] - optimum for f in finals) / random_starts,
              "mean_gap_usd": sum(gaps) / random_starts, "max_gap_usd": max(gaps), "min_gap_usd": min(gaps),
              "reached_optimum": sum(g < 1e-3 for g in gaps)}
    # neighbourhood ablation: final gap of the descent with fewer neighbourhoods
    ablation = {}
    rng = random.Random(seed + 2)
    random_calendars = [random_start(model, oracle, rng) for _ in range(random_starts)]
    for label_n, nb in (("shift", ("shift",)), ("shift+swap", ("shift", "swap")), ("shift+swap+joint", ("shift", "swap", "joint"))):
        entry = {}
        for row in rows:
            if "start_calendar" not in row:
                continue
            st = State(oracle, [row["start_calendar"][j["job_id"]] for j in model.jobs])
            descent(st, random.Random(seed), {}, nb)
            entry[row["start_rule"]] = st.total - optimum
        gaps = []
        for cal in random_calendars:
            st = State(oracle, cal)
            descent(st, random.Random(seed), {}, nb)
            gaps.append(st.total - optimum)
        entry["random_reached_optimum"] = sum(g < 1e-3 for g in gaps)
        entry["random_mean_gap_usd"] = sum(gaps) / len(gaps)
        ablation[label_n] = entry
    robust["ablation_final_gap_usd"] = ablation
    # full-year replay (or independent re-pricing) of every distinct calendar that appears
    if replay is None:
        return rows, robust
    replays = {}
    for key, cal in calendars.items():
        replays[key] = replay(model, cal)
    for row in rows:
        if "start_calendar" not in row:
            continue
        for part, cal in (("start", row["start_calendar"]), ("descent", row["descent"]["calendar"]),
                          ("sa_ls", row["sa"]["after_descent_calendar"])):
            row[f"{part}_replay"] = replays[tuple(sorted(cal.items()))]
    return rows, robust


def replay_factory(full_hour_model):
    def replay(model, calendar):
        out = {}
        for name, full in (("representative_usd", False), ("full_year_usd", True)):
            if full_hour_model and not full:
                continue
            out[name] = model.evaluate(calendar, full_hours=full)["incremental_cost_usd"]
        return out
    return replay


def rep_tables(seed=42, sizes=(10, 20, 30)):
    OUT.mkdir(parents=True, exist_ok=True)
    result = {"seed": seed, "cases": []}
    for n in sizes:
        instance, screening = ensure_screening(n, "data/processed")
        t = time.perf_counter()
        model = ConfigurationModel(instance, "data/processed", screening)
        pricing = time.perf_counter() - t
        sep = {(r["job_id"], int(r["start_week"])): float(r["incremental_cost_usd"])
               for r in read_csv(Path(screening) / "separable_start_costs.csv")}
        report, milp = model.solve(time_limit=120)
        optimum = report["incumbent_incremental_usd"]
        stored = json.loads(Path(f"results/core{n}_configuration/solver.json").read_text())["incumbent_incremental_usd"]
        assert abs(optimum - stored) < 0.05, (optimum, stored)
        milp_full = model.evaluate(milp, full_hours=True)["incremental_cost_usd"]
        rows, robust = run_instance(f"core{n}", model, sep, optimum, replay_factory(False), seed)
        result["cases"].append({"jobs": n, "instance": Path(instance).name, "pricing": "3 representative hours per week",
                                "configurations": len(model.configurations), "pricing_seconds": pricing,
                                "table_optimum_usd": optimum, "milp_solve_seconds": report["solve_seconds"],
                                "milp_calendar": milp, "milp_full_year_usd": milp_full,
                                "rows": rows, "random_start_descent": robust})
        (OUT / "rep_results.json").write_text(json.dumps(result, indent=1))
    return result


def full_hour_core10(seed=42):
    OUT.mkdir(parents=True, exist_ok=True)
    instance, screening = ensure_screening(10, "data/processed")
    t = time.perf_counter()
    model = ConfigurationModel(instance, "data/processed", screening, full_hour_pricing=True)
    pricing = time.perf_counter() - t
    print(f"full-hour table: {len(model.configurations)} configurations, {len(model.oracle_cache)} LPs, "
          f"{pricing:.0f}s", flush=True)
    lps = len(model.oracle_cache)
    sep = {(r["job_id"], int(r["start_week"])): float(r["incremental_cost_usd"])
           for r in read_csv(Path(screening) / "separable_start_costs.csv")}
    report, milp = model.solve(time_limit=120)
    optimum = report["incumbent_incremental_usd"]
    rows, robust = run_instance("core10 full-hour", model, sep, optimum, replay_factory(True), seed)
    # independent check of the best calendar: clear the LP cache and re-price all 8,736 hours
    best_row = min((r for r in rows if "descent" in r), key=lambda r: r["sa"]["after_descent_objective_usd"])
    model.oracle_cache.clear()
    fresh = model.evaluate(best_row["sa"]["after_descent_calendar"], full_hours=True)["incremental_cost_usd"]
    result = {"seed": seed, "instance": Path(instance).name, "pricing": "all 8,736 hours",
              "configurations": len(model.configurations), "pricing_lps": lps, "pricing_seconds": pricing,
              "table_optimum_usd": optimum, "milp_calendar": milp, "milp_solve_seconds": report["solve_seconds"],
              "rows": rows, "random_start_descent": robust,
              "fresh_replay_best_calendar_usd": fresh}
    (OUT / "full_hour_results.json").write_text(json.dumps(result, indent=1))
    return result


def grid(seed=42):
    """Descent only (no SA, no full-year replay) on the other eleven 10-job instances."""
    OUT.mkdir(parents=True, exist_ok=True)
    result = {"seed": seed, "cases": []}
    for sd in (42, 43, 44):
        for k in (1, 2):
            for width in ("narrow", "wide"):
                name = f"s{sd}_j10_k{k}_{width}"
                if name == "s42_j10_k2_narrow":
                    continue
                instance, screening = f"data/instances/{name}", f"data/screening/{name}"
                t = time.perf_counter()
                model = ConfigurationModel(instance, "data/processed", screening)
                pricing = time.perf_counter() - t
                sep = {(r["job_id"], int(r["start_week"])): float(r["incremental_cost_usd"])
                       for r in read_csv(Path(screening) / "separable_start_costs.csv")}
                report, milp = model.solve(time_limit=120)
                rows, robust = run_instance(name, model, sep, report["incumbent_incremental_usd"], None, seed,
                                            sa_iterations=0)
                result["cases"].append({"instance": name, "configurations": len(model.configurations),
                                        "pricing_seconds": pricing, "table_optimum_usd": report["incumbent_incremental_usd"],
                                        "rows": rows, "random_start_descent": robust})
                (OUT / "grid_results.json").write_text(json.dumps(result, indent=1))
    return result


def summarize():
    """Collect the table numbers from the three result files into summary.json and table_rows.tex."""
    rep = json.loads((OUT / "rep_results.json").read_text())
    full = json.loads((OUT / "full_hour_results.json").read_text())
    grid_file = OUT / "grid_results.json"
    table, tex = [], []
    blocks = [(f"core{c['jobs']}", c["table_optimum_usd"], c["milp_full_year_usd"], c["rows"], c["random_start_descent"],
               c["pricing_seconds"], "representative") for c in rep["cases"]]
    blocks.append(("core10 full-hour", full["table_optimum_usd"], full["table_optimum_usd"], full["rows"],
                   full["random_start_descent"], full["pricing_seconds"], "full-hour"))
    for name, opt, milp_year, rows, robust, pricing, kind in blocks:
        for r in rows:
            moves = r["descent"]["moves"]
            entry = {"instance": name, "table_pricing": kind, "start_rule": r["start_rule"],
                     "table_optimum_usd": opt, "start_objective_usd": r["start_objective_usd"],
                     "start_gap_usd": r["start_gap_usd"], "descent_objective_usd": r["descent"]["objective_usd"],
                     "descent_gap_usd": r["descent"]["gap_usd"], "descent_moves": moves,
                     "descent_moves_total": sum(moves.values()), "descent_seconds": r["descent"]["seconds"],
                     "sa_best_gap_usd": r["sa"]["gap_usd"], "sa_ls_gap_usd": r["sa"]["after_descent_gap_usd"],
                     "sa_iterations": r["sa"]["iterations"], "sa_accepted_moves": r["sa"]["accepted"],
                     "sa_ls_seconds": r["sa"]["seconds"], "table_build_seconds": pricing,
                     "full_year_start_usd": r["start_replay"]["full_year_usd"],
                     "full_year_descent_usd": r["descent_replay"]["full_year_usd"],
                     "full_year_sa_ls_usd": r["sa_ls_replay"]["full_year_usd"],
                     "full_year_milp_table_optimum_usd": milp_year}
            table.append(entry)
            if r["start_rule"] == "edd":
                tex.append(r"\multicolumn{11}{l}{\emph{%s: table optimum %.1f kUSD, MILP calendar full-year %.1f kUSD}} \\"
                           % (name.replace(" full-hour", "") + (", full-hour table" if kind == "full-hour" else ", representative-hour table"),
                              opt / 1e3, milp_year / 1e3))
            usd = lambda x: f"{round(x):d}"
            tex.append(" & ".join([r["start_rule"].replace("_", " "),
                f"{r['start_objective_usd']/1e3:.1f}", f"{r['descent']['objective_usd']/1e3:.1f}",
                usd(r["start_gap_usd"]), usd(r["descent"]["gap_usd"]), str(sum(moves.values())),
                f"{r['descent']['seconds']:.3f}", usd(r["sa"]["after_descent_gap_usd"]), f"{r['sa']['seconds']:.1f}",
                f"{r['start_replay']['full_year_usd']/1e3:.1f}", f"{r['descent_replay']['full_year_usd']/1e3:.1f}"])
                + r" \\")
    out = {"seed": rep["seed"], "rows": table,
           "random_start_descent": {b[0]: b[4] for b in blocks},
           "rep_optimum_usd": {f"core{c['jobs']}": c["table_optimum_usd"] for c in rep["cases"]},
           "full_hour_optimum_usd": full["table_optimum_usd"],
           "full_hour_fresh_replay_best_calendar_usd": full["fresh_replay_best_calendar_usd"],
           "full_hour_pricing_lps": full["pricing_lps"], "full_hour_pricing_seconds": full["pricing_seconds"]}
    if grid_file.exists():
        g = json.loads(grid_file.read_text())
        out["grid"] = [{"instance": c["instance"], "configurations": c["configurations"],
                        "table_optimum_usd": c["table_optimum_usd"],
                        "start_gap_usd": {r["start_rule"]: r["start_gap_usd"] for r in c["rows"] if "descent" in r},
                        "descent_gap_usd": {r["start_rule"]: r["descent"]["gap_usd"] for r in c["rows"] if "descent" in r},
                        "descent_moves": {r["start_rule"]: sum(r["descent"]["moves"].values()) for r in c["rows"] if "descent" in r},
                        "failed_rules": [r["start_rule"] for r in c["rows"] if "descent" not in r],
                        "random_start_descent": c["random_start_descent"]} for c in g["cases"]]
    (OUT / "summary.json").write_text(json.dumps(out, indent=1))
    (OUT / "table_rows.tex").write_text("\n".join(tex) + "\n")
    return out


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "rep"
    if mode == "rep":
        rep_tables(sizes=tuple(int(x) for x in sys.argv[2:]) or (10, 20, 30))
    elif mode == "summary":
        summarize()
    elif mode == "grid":
        grid()
    elif mode == "full":
        full_hour_core10()
    else:
        raise SystemExit(f"unknown mode {mode!r}; use rep [sizes...], full, grid or summary")
