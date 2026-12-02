"""Figure and table for the soft-deadline extension.

Reads results/extensions/tardiness/summary.json (and summary_full.json when present)
and writes report/extensions/tardiness_pareto.pdf plus the booktabs rows used in
report/extensions/tardiness.tex.

Run: python -m rts_maintenance.ext_tardiness_report
"""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

OUT = Path("results/extensions/tardiness")
FIG = Path("report/extensions/tardiness_pareto.pdf")
NAMES = {"s42_j10_k2_narrow": "s42 (core case)", "s43_j10_k2_narrow": "s43"}
BLUE, ORANGE, INK, MUTED = "#2a6ebb", "#c4561b", "#222222", "#666666"


def load(name):
    p = OUT / name
    return json.loads(p.read_text()) if p.exists() else None


def soft_rows(data, inst, weighting="unit"):
    return [r for r in data["instances"][inst]["rows"]
            if r["weighting"] == weighting and r["label"] == "soft"]


def frontier(rows):
    """One point per distinct calendar: (tardiness, rep cost, full-year cost, smallest lambda)."""
    seen = {}
    for r in sorted(rows, key=lambda r: r["lambda_usd_per_job_week"]):
        key = tuple(sorted(r["starts"].items()))
        seen.setdefault(key, r)
    return sorted(seen.values(), key=lambda r: (r["weighted_tardiness"], r["total_tardiness_job_weeks"]))


def figure(rep, full):
    sets = [("Representative-hour pricing (3 h/week)", rep)] + ([("All-hour pricing (8,736 h)", full)] if full else [])
    insts = list(rep["instances"])
    fig, axes = plt.subplots(len(sets), len(insts), figsize=(6.4, 2.9 * len(sets)), squeeze=False)
    for r_i, (title, data) in enumerate(sets):
        for c_i, inst in enumerate(insts):
            ax = axes[r_i][c_i]
            pts = frontier(soft_rows(data, inst))
            hard = next(r for r in data["instances"][inst]["rows"] if r["label"] == "hard" and r["weighting"] == "unit")
            xs = [p["total_tardiness_job_weeks"] for p in pts]
            same = all(abs(p["rep_network_cost_usd"] - p["full_year_cost_usd"]) < 0.1 for p in pts)
            ax.plot(xs, [p["rep_network_cost_usd"] / 1e3 for p in pts], "o-", color=BLUE, lw=2, ms=6,
                    label="Optimized = full-year replay" if same else "Optimized objective")
            if not same:
                ax.plot(xs, [p["full_year_cost_usd"] / 1e3 for p in pts], "s--", color=ORANGE, lw=2, ms=6,
                        label="Full-year replay")
            off = (5, 5) if same else (3, -12)
            for p in pts:
                lam = p["lambda_usd_per_job_week"]
                ax.annotate(f"{lam / 1000:g}k" if lam else "0", (p["total_tardiness_job_weeks"], p["rep_network_cost_usd"] / 1e3),
                            textcoords="offset points", xytext=off, fontsize=7, color=MUTED)
            ax.margins(y=0.12)
            ax.axhline(hard["full_year_cost_usd"] / 1e3, color=MUTED, lw=0.8, ls=":")
            ax.set_title(f"{NAMES[inst]}" + (f"\n{title}" if c_i == 0 else f"\n{title}"), fontsize=8.5, color=INK)
            ax.set_xlabel("Total tardiness (job-weeks)", fontsize=8)
            ax.set_ylabel("Cost above intact network (kUSD)", fontsize=8)
            ax.tick_params(labelsize=7.5)
            ax.spines[["top", "right"]].set_visible(False)
            ax.grid(alpha=0.25, lw=0.5)
            if c_i == 0:
                ax.legend(fontsize=7.5, frameon=False, loc="center right" if not same else "upper right")
    fig.text(0.5, 0.005, "Point labels: smallest lambda (USD/job-week, w=1) choosing the calendar. "
             "Dotted: hard-deadline calendar, full-year cost.", ha="center", fontsize=6.5, color=MUTED)
    fig.tight_layout(rect=(0, 0.02, 1, 1))
    FIG.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG)


def main():
    rep, full = load("summary.json"), load("summary_full.json")
    figure(rep, full)
    print("wrote", FIG)


if __name__ == "__main__":
    main()


GRID = [0, 1000, 5000, 10000, 25000, 50000, 100000]


def fmt(x):
    return f"{x:,.0f}".replace("-", "$-$").replace(",", "{,}")


def table_rows(rep, full):
    """Rows of the booktabs table: required lambda grid, unit weights, both pricings where available."""
    lines = []
    for inst in rep["instances"]:
        lines.append(rf"\multicolumn{{8}}{{l}}{{\textit{{{NAMES[inst]}}}}}\\")
        have_full = full is not None and inst in full["instances"]
        sel = [("hard", None)] + [("soft", g) for g in GRID]
        for label, lam in sel:
            def pick(data):
                return next(r for r in data["instances"][inst]["rows"] if r["weighting"] == "unit" and r["label"] == label
                            and r["lambda_usd_per_job_week"] == lam)
            a = pick(rep)
            name = r"$\infty$ (hard)" if lam is None else fmt(lam)
            cells = [name, fmt(a["rep_network_cost_usd"]), fmt(a["full_year_cost_usd"]),
                     str(a["total_tardiness_job_weeks"]), str(a["late_jobs"])]
            if have_full:
                b = pick(full)
                cells += [fmt(b["full_year_cost_usd"]), str(b["total_tardiness_job_weeks"]), str(b["late_jobs"])]
            else:
                cells += ["--"] * 3
            lines.append(" & ".join(cells) + r"\\")
        lines.append(r"\midrule")
    return lines[:-1]


def breakpoints(data, inst, weighting):
    """Exact lambda at which each change of calendar happens, from the Pareto points of the grid."""
    pts = frontier([r for r in data["instances"][inst]["rows"] if r["weighting"] == weighting and r["label"] == "soft"])
    out = []
    for hi, lo in zip(pts, pts[1:]):   # hi: more tardiness, lo: less tardiness
        dT = hi["weighted_tardiness"] - lo["weighted_tardiness"]
        out.append((lo["weighted_tardiness"], hi["weighted_tardiness"],
                    (lo["rep_network_cost_usd"] - hi["rep_network_cost_usd"]) / dT))
    return out


def write_table_json(rep, full):
    """Every number of the report table plus value of deadline flexibility and breakpoints."""
    out = {"unit": "USD above intact network; lambda in USD per job-week; tardiness in job-weeks", "instances": {}}
    for inst in rep["instances"]:
        entry = {"rows": [], "value_of_flexibility_lambda0": {}, "breakpoints_usd_per_weighted_job_week": {}}
        for label, lam in [("hard", None)] + [("soft", g) for g in GRID] + [("soft_0plus", 0.01)]:
            row = {"lambda": lam, "label": label}
            for tag, data in (("rep_priced", rep), ("all_hour_priced", full)):
                if data is None or inst not in data["instances"]:
                    continue
                r = next(r for r in data["instances"][inst]["rows"] if r["weighting"] == "unit" and r["label"] == label
                         and r["lambda_usd_per_job_week"] == lam)
                row[tag] = {k: r[k] for k in ("rep_network_cost_usd", "full_year_cost_usd", "total_tardiness_job_weeks",
                                              "late_jobs", "max_tardiness_weeks")}
            entry["rows"].append(row)
        for tag, data in (("rep_priced", rep), ("all_hour_priced", full)):
            if data is None or inst not in data["instances"]:
                continue
            rows = {(r["weighting"], r["label"], r["lambda_usd_per_job_week"]): r for r in data["instances"][inst]["rows"]}
            h, z, z0 = rows[("unit", "hard", None)], rows[("unit", "soft", 0)], rows[("unit", "soft_0plus", 0.01)]
            entry["value_of_flexibility_lambda0"][tag] = {
                "optimized_objective_saving_usd": h["rep_network_cost_usd"] - z["rep_network_cost_usd"],
                "full_year_saving_usd_solver_pick": h["full_year_cost_usd"] - z["full_year_cost_usd"],
                "full_year_saving_usd_least_tardiness_tiebreak": h["full_year_cost_usd"] - z0["full_year_cost_usd"],
                "full_year_saving_pct_solver_pick": 100 * (h["full_year_cost_usd"] - z["full_year_cost_usd"]) / h["full_year_cost_usd"]}
            entry["breakpoints_usd_per_weighted_job_week"][tag] = {
                w: [{"tardiness_from": a, "tardiness_to": b, "crossing_lambda": c} for a, b, c in breakpoints(data, inst, w)]
                for w in ("unit", "duration")}
            entry.setdefault("weighted_rows", {})[tag] = [
                {k: r[k] for k in ("weighting", "lambda_usd_per_job_week", "label", "rep_network_cost_usd", "full_year_cost_usd",
                                   "total_tardiness_job_weeks", "weighted_tardiness", "late_jobs")}
                for r in data["instances"][inst]["rows"] if r["weighting"] == "duration"]
        out["instances"][inst] = entry
    (OUT / "table.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    rep, full = load("summary.json"), load("summary_full.json")
    write_table_json(rep, full)
    print("\n".join(table_rows(rep, full)))
    for inst in rep["instances"]:
        for w in ("unit", "duration"):
            print(inst, w, breakpoints(rep, inst, w))
