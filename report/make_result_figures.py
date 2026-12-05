"""Result figures of the final report (make_figures.py draws the others). Run from the repo root:
python report/make_result_figures.py

Every number is read from a results/ or data/processed/ file, except the lever values in panel (b)
of pricing_and_levers(), which are copied from the report's table of scheduling variants
(results/extensions/*/summary.json, results/sensitivity_full_hour/summary.json).
"""
import csv
import json
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

OUT = Path("report/figures")
BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"  # same categorical palette as make_figures.py
INK, MUTED, GRID, NEUTRAL = "#0b0b0b", "#52514e", "#e4e3df", "#a8a7a2"
plt.rcParams.update({"font.size": 8, "font.family": "serif", "axes.edgecolor": MUTED,
                     "axes.labelcolor": INK, "xtick.color": MUTED, "ytick.color": MUTED,
                     "axes.spines.top": False, "axes.spines.right": False})


def by_instance(path):
    return {r["instance"]: r for r in json.load(open(path))["rows"]}


def label(inst):
    seed, _, crews, win = inst.split("_")
    return f"seed {seed[1:]}, {crews[1:]} crew{'s' if crews[1:] != '1' else ''}" + ("" if win == "narrow" else ", wide")


def kusd(v):
    return f"{v / 1000:,.1f}k"


def representative_week(week=16):
    """One week of net load and the three representative hours that stand for it."""
    net = np.load("data/processed/hourly_arrays.npz")["net_load_mw"]
    hours = [int(r["hour_index"]) for r in csv.DictReader(open("data/processed/hours.csv")) if int(r["week"]) == week]
    assign = {int(r["hour_index"]): int(r["representative_hour_index"])
              for r in csv.DictReader(open("data/processed/hour_assignment.csv"))}
    reps = [r for r in csv.DictReader(open("data/processed/representative_hours.csv")) if int(r["week"]) == week]
    role_name = {"minimum_net_load": "minimum", "median_net_load": "lower median", "peak_net_load": "maximum"}
    role_col = {"minimum_net_load": AQUA, "median_net_load": BLUE, "peak_net_load": ORANGE}
    rep_col = {int(r["hour_index"]): role_col[r["role"]] for r in reps}
    x = np.arange(1, len(hours) + 1)
    y = net[hours]
    fig, ax = plt.subplots(figsize=(6.4, 1.7))
    ax.plot(x, y, color=NEUTRAL, linewidth=1.2, zorder=1)
    ax.scatter(x, y, s=7, c=[rep_col[assign[h]] for h in hours], zorder=2, linewidths=0)
    for r in reps:
        hi = int(r["hour_index"]); xi = hours.index(hi) + 1
        ax.scatter([xi], [net[hi]], s=55, color=role_col[r["role"]], edgecolor="white", linewidth=1.2, zorder=3)
        ax.annotate(f"{role_name[r['role']]}: weight {r['weight_hours']} h", (xi, net[hi]),
                    xytext=(8, -4), textcoords="offset points",
                    fontsize=7, color=INK, bbox=dict(fc="white", ec="none", pad=0.6, alpha=0.85))
    ax.set_xlim(0, 169)
    ax.legend(handles=[Patch(color=role_col[k], label=f"hours stood for by the {role_name[k]}") for k in ("minimum_net_load", "median_net_load", "peak_net_load")],
              loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=3, frameon=False, fontsize=7)
    ax.set_xticks(range(0, 169, 24), [f"day {d}" if d else "0" for d in range(0, 8)])
    ax.set_ylabel("Net load (MW)")
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(OUT / "representative_week.pdf")
    plt.close(fig)
    return {r["role"]: (r["weight_hours"], round(float(r["net_load_mw"]))) for r in reps}


def pricing_and_levers():
    """(a) pricing gain vs coupling saving per narrow instance; (b) value of each lever on the core case."""
    full = by_instance("results/sensitivity_full_hour/summary.json")
    rep = by_instance("results/sensitivity/summary.json")
    insts = sorted(i for i in full if i.endswith("narrow"))
    coupling = [full[i]["separable_year_usd"] - full[i]["network_year_usd"] for i in insts]
    gain = [rep[i]["network_milp_year_usd"] - full[i]["network_year_usd"] for i in insts]
    fig, (a, b) = plt.subplots(1, 2, figsize=(6.5, 2.7), gridspec_kw={"width_ratios": [1, 1], "wspace": 0.9})
    y = np.arange(len(insts))[::-1]; h = 0.38
    a.barh(y + h / 2, gain, height=h, color=BLUE, edgecolor="white", linewidth=1)
    a.barh(y - h / 2, coupling, height=h, color=ORANGE, edgecolor="white", linewidth=1)
    for yy, g, c in zip(y, gain, coupling):
        a.text(g + 1500, yy + h / 2, kusd(g), va="center", fontsize=6.5, color=INK)
        a.text(c + 1500, yy - h / 2, kusd(c), va="center", fontsize=6.5, color=INK)
    a.set_yticks(y, [label(i) for i in insts])
    a.set_xlim(0, max(gain) * 1.22)
    a.set_title("(a) Six narrow 10-job instances", fontsize=8, color=INK, pad=24)
    a.legend(handles=[Patch(color=BLUE, label="all hours vs. 3 (pricing gain)"),
                      Patch(color=ORANGE, label="together vs. alone (coupling)")],
              loc="lower center", bbox_to_anchor=(0.45, 1.0), ncol=1, frameon=False, fontsize=6.5)
    levers = [("Wide windows", 57071 - (-33302), "flex"), ("4 weeks of slack", 24522, "flex"),
              ("Free job splits", 9316, "flex"), ("Generator co-scheduling", 4092, "coord"),
              ("Pricing together", 1990, "coord"), ("Parallel circuits apart", -5103, "rule")]
    color = {"flex": BLUE, "coord": ORANGE, "rule": NEUTRAL}
    yb = np.arange(len(levers))[::-1]; vals = [v for _, v, _ in levers]
    b.barh(yb, vals, height=0.62, color=[color[k] for *_, k in levers], edgecolor="white", linewidth=1)
    for yy, v in zip(yb, vals):
        b.text(v + (1800 if v >= 0 else -1800), yy, kusd(v), va="center",
               ha="left" if v >= 0 else "right", fontsize=6.5, color=INK)
    b.set_yticks(yb, [n for n, *_ in levers])
    b.axvline(0, color=MUTED, linewidth=0.8)
    b.set_xlim(-26000, 118000)
    b.set_title("(b) Core 10-job case, levers", fontsize=8, color=INK, pad=24)
    b.legend(handles=[Patch(color=BLUE, label="flexibility"), Patch(color=ORANGE, label="coordination"),
                      Patch(color=NEUTRAL, label="policy rule (a cost)")],
             loc="lower right", frameon=False, fontsize=6.5)
    for ax in (a, b):
        ax.grid(axis="x", color=GRID, linewidth=0.6); ax.set_axisbelow(True)
        ax.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v / 1000:.0f}k"))
        ax.set_xlabel("Full-year saving (USD)")
    fig.subplots_adjust(left=0.165, right=0.99, top=0.82, bottom=0.15)
    fig.savefig(OUT / "pricing_and_levers.pdf")
    plt.close(fig)



def calendar_gaps():
    """Full-year cost of each calendar above the network-aware MILP's, core family."""
    heur = {c["jobs"]: c["rules"] for c in json.load(open("results/heuristics/summary.json"))["cases"]}
    comp = {10: "results/core10/comparison.json", 20: "results/core20_configuration/comparison.json",
            30: "results/core30_configuration/comparison.json"}
    sizes = [10, 20, 30]
    series = {"EDD rule": [], "Separable greedy": [], "Separable MILP": []}
    net_year = {}
    for n in sizes:
        c = json.load(open(comp[n]))
        net = c["network_coupled"]["full_hour_evaluation"]["incremental_cost_usd"]
        net_year[n] = net
        series["EDD rule"].append(heur[n]["edd"]["full_hour_evaluation"]["incremental_cost_usd"] - net)
        series["Separable greedy"].append(heur[n]["separable_greedy"]["full_hour_evaluation"]["incremental_cost_usd"] - net)
        series["Separable MILP"].append(c["separable"]["full_hour_evaluation"]["incremental_cost_usd"] - net)
    colors = {"EDD rule": NEUTRAL, "Separable greedy": AQUA, "Separable MILP": BLUE}
    fig, ax = plt.subplots(figsize=(5.0, 2.2))
    x = np.arange(len(sizes)); w = 0.26
    for k, (name, vals) in enumerate(series.items()):
        xs = x + (k - 1) * w
        ax.bar(xs, vals, width=w, color=colors[name], edgecolor="white", linewidth=1, label=name)
        for xx, v in zip(xs, vals):
            ax.text(xx, v + 2000, kusd(v), ha="center", va="bottom", fontsize=6.5, color=INK)
    ax.set_xticks(x, [f"{n} jobs" for n in sizes])
    ax.set_ylabel("Full-year gap (USD)")
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v / 1000:.0f}k"))
    ax.set_ylim(0, max(max(v) for v in series.values()) * 1.15)
    ax.grid(axis="y", color=GRID, linewidth=0.6); ax.set_axisbelow(True)
    ax.legend(loc="upper left", frameon=False, fontsize=7)
    fig.tight_layout()
    fig.savefig(OUT / "calendar_gaps.pdf")
    plt.close(fig)
    return {k: [round(v) for v in vs] for k, vs in series.items()}, {n: round(v) for n, v in net_year.items()}



if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    print("representative_week", representative_week())
    print("calendar_gaps", calendar_gaps())
    pricing_and_levers()
