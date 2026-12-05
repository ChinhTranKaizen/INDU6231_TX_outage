"""Operator-style calendar rules on top of the weekly configuration MILP.

Each rule is a set of rows on the start variables x and activity variables y.
Rules do not change what a weekly outage set costs, so one ConfigurationModel
prices every set once and every rule re-solves the same MILP with extra rows.

Rules
  prec_either   parallel circuits never overlap (one finishes before the other starts)
  prec_12/21    fixed order on every parallel pair (-1 first / -2 first)
  space_gG_*    >= G idle weeks between jobs on parallel circuits ("par") or on
                circuits that share a bus ("bus")
  cap_U         at most U jobs active in any week, all areas
  blackout_*    no outage in a set of weeks
  combined      prec_either + space_g1 + cap_3 + peak blackout (B=3)

Run:  python -m rts_maintenance.ext_operating_rules [--instances a,b] [--full-hour-core] [--skip-rep] [--time-limit S]
"""
import argparse
import itertools
import time
from pathlib import Path


from .configuration import ConfigurationModel
from .io import write_csv, write_json

OUT = Path("results/extensions/operating_rules")
NARROW10 = ["s42_j10_k2_narrow", "s42_j10_k1_narrow", "s43_j10_k2_narrow",
            "s43_j10_k1_narrow", "s44_j10_k2_narrow", "s44_j10_k1_narrow"]


def circuit_pairs(model):
    """Job-index pairs on parallel circuits (same endpoint set) and on circuits sharing a bus."""
    ends = {b["branch_id"]: {b["from_bus"], b["to_bus"]} for b in model.d.branches}
    parallel, shared = [], []
    for a, b in itertools.combinations(range(len(model.jobs)), 2):
        ea, eb = ends[model.jobs[a]["branch_id"]], ends[model.jobs[b]["branch_id"]]
        if ea == eb:
            parallel.append((a, b))
        if ea & eb:
            shared.append((a, b))
    return parallel, shared


class OperatingRuleModel(ConfigurationModel):
    """ConfigurationModel whose calendar rows can be swapped without re-pricing."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._base = len(self.rows.lower)
        self._nnz = len(self.rows.i)
        self.parallel_pairs, self.shared_pairs = circuit_pairs(self)
        self.net_load_week = {t: float(self.d.net_load[(t - 1) * 168:t * 168].mean()) for t in range(1, 53)}

    # ---- row builders -------------------------------------------------
    def _start_cols(self, job):
        return [(k, s) for k, (j, s) in enumerate(self.starts) if j == job]

    def _add_rule(self, spec):
        kind = spec["kind"]
        if kind == "prec_either":
            # Disjunction "j before k or k before j" = no common week, written with
            # y only; it needs no order binary because y is contiguous per job.
            for a, b in self.parallel_pairs:
                for t in self.weeks:
                    self.rows.add([(self.y(a, t), 1), (self.y(b, t), 1)], upper=1)
        elif kind == "prec_fixed":
            for a, b in self.parallel_pairs:
                first, second = (a, b) if spec["first"] == "lower" else (b, a)
                p = self.jobs[first]["duration_weeks"]
                # S_second >= S_first + p_first
                self.rows.add([(k, s + p) for k, s in self._start_cols(first)]
                              + [(k, -s) for k, s in self._start_cols(second)], upper=0)
        elif kind == "spacing":
            pairs = self.parallel_pairs if spec["scope"] == "par" else self.shared_pairs
            g = spec["g"]
            for a, b in pairs:
                for t in self.weeks:
                    for d in range(g + 1):
                        if t + d not in self.week_position:
                            continue
                        self.rows.add([(self.y(a, t), 1), (self.y(b, t + d), 1)], upper=1)
                        if d:
                            self.rows.add([(self.y(b, t), 1), (self.y(a, t + d), 1)], upper=1)
        elif kind == "cap":
            for t in self.weeks:
                self.rows.add([(self.y(i, t), 1) for i in range(len(self.jobs))], upper=spec["U"])
        elif kind == "blackout":
            for t in spec["weeks"]:
                if t in self.week_position:
                    self.rows.add([(self.y(i, t), 1) for i in range(len(self.jobs))], upper=0)
        elif kind == "combined":
            for part in spec["parts"]:
                self._add_rule(part)
        else:
            raise ValueError(kind)

    # ---- independent rule check on a calendar -------------------------
    def satisfies(self, spec, starts):
        iv = {i: (starts[j["job_id"]], starts[j["job_id"]] + j["duration_weeks"] - 1)
              for i, j in enumerate(self.jobs)}
        kind = spec["kind"]
        if kind == "prec_either":
            return all(iv[a][1] < iv[b][0] or iv[b][1] < iv[a][0] for a, b in self.parallel_pairs)
        if kind == "prec_fixed":
            ok = True
            for a, b in self.parallel_pairs:
                first, second = (a, b) if spec["first"] == "lower" else (b, a)
                ok &= iv[first][1] < iv[second][0]
            return ok
        if kind == "spacing":
            pairs = self.parallel_pairs if spec["scope"] == "par" else self.shared_pairs
            return all(iv[b][0] - iv[a][1] - 1 >= spec["g"] or iv[a][0] - iv[b][1] - 1 >= spec["g"]
                       for a, b in pairs)
        if kind == "cap":
            return all(sum(iv[i][0] <= t <= iv[i][1] for i in iv) <= spec["U"] for t in range(1, 53))
        if kind == "blackout":
            return all(not (iv[i][0] <= t <= iv[i][1]) for i in iv for t in spec["weeks"])
        if kind == "combined":
            return all(self.satisfies(p, starts) for p in spec["parts"])
        raise ValueError(kind)

    # ---- solve with rule rows -----------------------------------------
    def _restore(self):
        for name, keep in (("i", self._nnz), ("j", self._nnz), ("v", self._nnz),
                           ("lower", self._base), ("upper", self._base)):
            del getattr(self.rows, name)[keep:]

    def solve_rule(self, spec, time_limit=120):
        self._restore()
        try:
            if spec is not None:
                self._add_rule(spec)
            self.constraint = self.rows.constraint(self.nvars)
            return self.solve(time_limit=time_limit)
        finally:
            self._restore()
            self.constraint = self.rows.constraint(self.nvars)


def diagnose(model, spec):
    """Cheap window-level reason for infeasibility (None if windows alone do not explain it)."""
    kind, notes = spec["kind"], []
    starts_of = {i: [t for j, t in model.starts if j == i] for i in range(len(model.jobs))}
    dur = {i: model.jobs[i]["duration_weeks"] for i in range(len(model.jobs))}
    if kind in ("blackout", "combined"):
        parts = [spec] if kind == "blackout" else [p for p in spec["parts"] if p["kind"] == "blackout"]
        for part in parts:
            for i, ss in starts_of.items():
                ok = [t for t in ss if not any(t <= w < t + dur[i] for w in part["weeks"])]
                if not ok:
                    notes.append(f"{model.jobs[i]['job_id']} has no start that avoids weeks {part['weeks']}")
    if kind == "prec_fixed":
        for a, b in model.parallel_pairs:
            f, sec = (a, b) if spec["first"] == "lower" else (b, a)
            if not any(t2 >= t1 + dur[f] for t1 in starts_of[f] for t2 in starts_of[sec]):
                notes.append(f"windows of {model.jobs[f]['job_id']} and {model.jobs[sec]['job_id']} admit no "
                             f"{model.jobs[f]['branch_id']}-before-{model.jobs[sec]['branch_id']} order")
    return "; ".join(notes) or None


def build_rules(model, base_starts, time_limit=20):
    """Rule catalogue for one instance. Blackout weeks come from net load and from the base calendar."""
    active = {t: sum(base_starts[j["job_id"]] <= t < base_starts[j["job_id"]] + j["duration_weeks"] for j in model.jobs)
              for t in model.weeks}
    by_load = sorted(model.weeks, key=lambda t: -model.net_load_week[t])
    by_busy = sorted(model.weeks, key=lambda t: (-active[t], t))
    rules = {
        "prec_either": {"kind": "prec_either"},
        "prec_12": {"kind": "prec_fixed", "first": "lower"},
        "prec_21": {"kind": "prec_fixed", "first": "higher"},
        "space_g1_par": {"kind": "spacing", "g": 1, "scope": "par"},
        "space_g2_par": {"kind": "spacing", "g": 2, "scope": "par"},
    }
    if sorted(model.parallel_pairs) != sorted(model.shared_pairs):
        rules["space_g1_bus"] = {"kind": "spacing", "g": 1, "scope": "bus"}
        rules["space_g2_bus"] = {"kind": "spacing", "g": 2, "scope": "bus"}
    rules.update({"cap_U3": {"kind": "cap", "U": 3}, "cap_U2": {"kind": "cap", "U": 2}})
    for b in (1, 2, 3, 5):
        rules[f"blackout_peak{b}"] = {"kind": "blackout", "weeks": sorted(by_load[:b]),
                                      "basis": f"{b} highest mean net-load weeks inside the job windows"}
    for b in (1, 3):
        rules[f"blackout_stress{b}"] = {"kind": "blackout", "weeks": sorted(by_busy[:b]),
                                        "basis": f"{b} busiest weeks of the unconstrained calendar (adversarial)"}
    # Largest peak-load blackout the windows and crews can absorb, grown one week at a time.
    chosen = []
    for t in by_load:
        report, cal = model.solve_rule({"kind": "blackout", "weeks": sorted(chosen + [t])}, time_limit)
        if cal is not None:
            chosen.append(t)
    rules["blackout_greedy"] = {"kind": "blackout", "weeks": sorted(chosen),
                                "basis": "peak net-load weeks added greedily while the MILP stays feasible"}
    summer = [t for t in range(26, 37)]
    rules["blackout_summer"] = {"kind": "blackout", "weeks": summer,
                                "basis": "weeks 26-36 (late June to early Sept), outside every window"}
    rules["combined"] = {"kind": "combined", "parts": [rules["prec_either"], rules["space_g1_par"],
                                                      rules["cap_U3"], rules["blackout_peak1"]]}
    return rules, {"peak_concurrency_unconstrained": max(active.values()), "weekly_active_jobs": active}


def replay(model, starts, full=True):
    if starts is None:
        return None
    try:
        r = model.evaluate(starts, full_hours=full)
        return {"incremental_usd": r["incremental_cost_usd"], "network_feasible": r["network_feasible"],
                "shed_mwh": r["shed_mwh"]}
    except RuntimeError as exc:
        if "infeasible" not in str(exc).lower():
            raise
        return {"incremental_usd": None, "network_feasible": False, "shed_mwh": None, "reason": str(exc)[:160]}


def run_instance(name, full_hour_pricing=False, time_limit=120, tag=None):
    tag = tag or name
    started = time.perf_counter()
    model = OperatingRuleModel(Path("data/instances") / name, "data/processed", Path("data/screening") / name,
                               full_hour_pricing=full_hour_pricing)
    pricing_s = time.perf_counter() - started
    print(f"[{tag}] priced {len(model.configurations)} configurations in {pricing_s:.0f}s", flush=True)
    base_report, base = model.solve_rule(None, time_limit)
    rules, info = build_rules(model, base)
    base_rep_obj = base_report["incumbent_incremental_usd"]
    base_full = replay(model, base)
    result = {"instance": name, "tag": tag, "full_hour_pricing": full_hour_pricing,
              "configurations": len(model.configurations), "pricing_seconds": pricing_s,
              "parallel_pairs": [[model.jobs[a]["branch_id"], model.jobs[b]["branch_id"]] for a, b in model.parallel_pairs],
              "bus_sharing_pairs_equal_parallel": sorted(model.parallel_pairs) == sorted(model.shared_pairs),
              "blackout_weeks": {k: v["weeks"] for k, v in rules.items() if v["kind"] == "blackout"},
              "peak_concurrency_unconstrained": info["peak_concurrency_unconstrained"],
              "base": {"status": base_report["status"], "gap": base_report["reported_mip_gap"],
                       "model_usd": base_rep_obj, "year_replay_usd": base_full["incremental_usd"],
                       "starts": base},
              "rules": {}}
    calendars = [dict(rule="unconstrained", **row) for row in model.calendar_rows(base)]
    for rname, spec in rules.items():
        t0 = time.perf_counter()
        entry = {"spec": spec}
        if model.satisfies(spec, base):
            entry.update(status="base_calendar_satisfies_rule", binding=False, starts=base,
                         model_usd=base_rep_obj, model_price_usd=0.0, year_replay_usd=base_full["incremental_usd"],
                         year_price_usd=0.0)
            cal = base
        else:
            report, cal = model.solve_rule(spec, time_limit)
            entry.update(status={0: "optimal", 1: "time_limit", 2: "infeasible"}.get(report["status"], str(report["status"])),
                         binding=True, mip_gap=report["reported_mip_gap"], solve_seconds=report["solve_seconds"])
            if cal is None:
                entry["why"] = diagnose(model, spec)
            if cal is None:
                entry.update(starts=None, model_usd=None, model_price_usd=None, year_replay_usd=None, year_price_usd=None)
            else:
                if not model.satisfies(spec, cal):
                    raise RuntimeError(f"{rname}: calendar violates its own rule")
                full = replay(model, cal)
                entry.update(starts=cal, model_usd=report["incumbent_incremental_usd"],
                             model_price_usd=report["incumbent_incremental_usd"] - base_rep_obj,
                             year_replay_usd=full["incremental_usd"], network_feasible=full["network_feasible"],
                             year_price_usd=None if full["incremental_usd"] is None else full["incremental_usd"] - base_full["incremental_usd"])
                if full_hour_pricing and (full["incremental_usd"] is None
                                          or abs(full["incremental_usd"] - report["incumbent_incremental_usd"]) > 0.05):
                    raise RuntimeError(f"{rname}: full-hour model objective and replay disagree")
        entry["seconds"] = time.perf_counter() - t0
        result["rules"][rname] = entry
        if cal is not None:
            calendars += [dict(rule=rname, **row) for row in model.calendar_rows(cal)]
        print(f"[{tag}] {rname:18s} {entry['status']:30s} model_price={entry['model_price_usd']} "
              f"year_price={entry['year_price_usd']}", flush=True)
    result["seconds"] = time.perf_counter() - started
    OUT.mkdir(parents=True, exist_ok=True)
    write_json(OUT / f"{tag}.json", result)
    write_csv(OUT / f"{tag}_calendars.csv", calendars)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--instances", default=",".join(NARROW10))
    ap.add_argument("--full-hour-core", action="store_true")
    ap.add_argument("--skip-rep", action="store_true")
    ap.add_argument("--time-limit", type=float, default=120)
    args = ap.parse_args()
    if not args.skip_rep:
        for name in args.instances.split(","):
            run_instance(name, time_limit=args.time_limit)
    if args.full_hour_core:
        run_instance("s42_j10_k2_narrow", full_hour_pricing=True, time_limit=args.time_limit,
                     tag="s42_j10_k2_narrow_fullhour")


if __name__ == "__main__":
    main()
