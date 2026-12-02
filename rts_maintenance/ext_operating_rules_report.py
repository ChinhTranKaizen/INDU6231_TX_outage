"""Collect results/extensions/operating_rules/*.json into summary.json and the LaTeX table rows.

Run: python -m rts_maintenance.ext_operating_rules_report
"""
import json

from .ext_operating_rules import OUT

EXACT, CORE = "s42_j10_k2_narrow_fullhour", "s42_j10_k2_narrow"
RULES = [("prec_either", "Parallel circuits never overlap (either order)"),
         ("prec_12", "Fixed order, circuit -1 first"), ("prec_21", "Fixed order, circuit -2 first"),
         ("space_g1_par", "Spacing $g=1$ week"), ("space_g2_par", "Spacing $g=2$ weeks"),
         ("cap_U3", "System cap $U=3$"), ("cap_U2", "System cap $U=2$"),
         ("blackout_peak1", "Blackout: peak net-load week"), ("blackout_peak2", "Blackout: 2 peak weeks"),
         ("blackout_peak3", "Blackout: 3 peak weeks"),
         ("blackout_stress1", "Blackout: busiest week of base calendar"),
         ("blackout_greedy", "Blackout: largest feasible peak set"),
         ("blackout_summer", "Blackout: weeks 26--36"),
         ("combined", "Combined (either order, $g=1$, $U=3$, peak week)")]


def f(v):
    return f"{v:,.0f}".replace("-", "$-$").replace(",", "\\,")


def main():
    data = {p.stem: json.loads(p.read_text()) for p in sorted(OUT.glob("s4*.json"))}
    others = [n for n in data if n not in (EXACT, CORE)]
    summary = {"units": "USD above the unconstrained optimum of the same pricing resolution; 'year' = replay on all "
                        "8,736 hours; 'model' = MILP objective on the pricing hours",
               "exact_column": f"{EXACT}: pricing and MILP on all 8,736 hours, price = optimum(rule) - optimum(none)",
               "rep_columns": "representative-hour pricing (156 hours); year price = replay(rule calendar) - "
                              "replay(unconstrained calendar)",
               "instances": {}, "table_aggregates_other5": {}}
    for tag, r in data.items():
        summary["instances"][tag] = {
            "full_hour_pricing": r["full_hour_pricing"], "configurations": r["configurations"],
            "pricing_seconds": r["pricing_seconds"], "base_year_usd": r["base"]["year_replay_usd"],
            "base_model_usd": r["base"]["model_usd"], "base_starts": r["base"]["starts"],
            "peak_concurrency_unconstrained": r["peak_concurrency_unconstrained"],
            "parallel_pairs": r["parallel_pairs"], "blackout_weeks": r["blackout_weeks"],
            "rules": {k: {fld: v.get(fld) for fld in ("status", "binding", "model_price_usd", "year_price_usd",
                                                       "year_replay_usd", "why", "starts")}
                      for k, v in r["rules"].items()}}

    def cell(tag, rule, key):
        e = data[tag]["rules"][rule]
        return "infeasible" if e["status"] == "infeasible" else f(e[key])

    rows = []
    for rule, label in RULES:
        vals = [data[n]["rules"][rule] for n in others]
        inf = sum(v["status"] == "infeasible" for v in vals)
        ok = [v["year_price_usd"] for v in vals if v["status"] != "infeasible"]
        rng = "all infeasible" if not ok else f"{f(min(ok))} to {f(max(ok))}" + (f" ({inf} inf.)" if inf else "")
        summary["table_aggregates_other5"][rule] = {"min_max": [min(ok), max(ok)] if ok else None, "infeasible": inf}
        rows.append(f"{label} & {cell(EXACT, rule, 'year_price_usd')} & {cell(CORE, rule, 'model_price_usd')} & "
                    f"{cell(CORE, rule, 'year_price_usd')} & {rng} \\\\")
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1))
    (OUT / "table_rows.tex").write_text("\n".join(rows))
    print("\n".join(rows))


if __name__ == "__main__":
    main()
