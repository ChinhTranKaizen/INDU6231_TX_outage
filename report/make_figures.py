"""Figures for the final report. Run from the repo root: python report/make_figures.py"""
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

OUT = Path("report/figures")
AREA = {1: "#2a78d6", 2: "#eb6834", 3: "#1baf7a"}  # categorical slots 1-3, validated palette
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#e4e3df"
plt.rcParams.update({"font.size": 8, "font.family": "serif", "axes.edgecolor": MUTED,
                     "axes.labelcolor": INK, "xtick.color": MUTED, "ytick.color": MUTED})


def rows(path):
    with open(path) as f:
        return list(csv.DictReader(f))


def gantt():
    panels = [("Separable MILP", "results/core10/separable_calendar.csv"),
              ("Network-aware MILP", "results/core10/network_calendar.csv"),
              ("N-1 secure (4 exceptions)", "results/n_minus_one_pocket_exceptions/core10/calendar.csv")]
    for rule, title in (("edd", "EDD rule"),):
        p = Path(f"results/heuristics/j10_{rule}_calendar.csv")
        if p.exists():
            panels.append((title, str(p)))
    fig, axes = plt.subplots(1, len(panels), figsize=(7.0, 2.6), sharey=True)
    order = [r["job_id"] for r in rows(panels[0][1])]
    branch = {r["job_id"]: r["branch_id"] for r in rows(panels[0][1])}
    for ax, (title, path) in zip(axes, panels):
        cal = {r["job_id"]: r for r in rows(path)}
        for y, job in enumerate(order):
            r = cal[job]
            s, d = int(r["start_week"]), int(r["duration_weeks"])
            ax.barh(y, d, left=s - 0.5, height=0.62, color=AREA[int(r["crew_area"])],
                    edgecolor="white", linewidth=1.0)
        ax.set_title(title, fontsize=8, color=INK)
        ax.set_xlim(3.5, 18.5)
        ax.set_xticks(range(4, 19, 2))
        ax.grid(axis="x", color=GRID, linewidth=0.6)
        ax.set_axisbelow(True)
        ax.set_xlabel("Week of 2020")
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
    axes[0].set_yticks(range(len(order)))
    axes[0].set_yticklabels([f"{j} {branch[j]}" for j in order])
    axes[0].invert_yaxis()
    fig.legend(handles=[Patch(color=AREA[a], label=f"Area {a} crew") for a in AREA],
               loc="lower center", ncol=3, frameon=False, bbox_to_anchor=(0.5, -0.04))
    fig.tight_layout(rect=(0, 0.06, 1, 1))
    fig.savefig(OUT / "gantt_core10.pdf", bbox_inches="tight")
    plt.close(fig)


def crew_use():
    """Crews in use per area and week for the network-aware 30-job calendar."""
    path = Path("results/core30_configuration/calendar.csv")
    if not path.exists():
        return
    cal = rows(path)
    weeks = range(1, 53)
    fig, ax = plt.subplots(figsize=(7.0, 1.7))
    bottom = [0] * 52
    for a in AREA:
        use = [sum(1 for r in cal if int(r["crew_area"]) == a and int(r["start_week"]) <= w <= int(r["finish_week"]))
               for w in weeks]
        ax.bar(list(weeks), use, bottom=bottom, color=AREA[a], width=0.8, edgecolor="white", linewidth=1.0,
               label=f"Area {a}")
        bottom = [b + u for b, u in zip(bottom, use)]
    ax.set_xlim(0.5, 52.5)
    ax.set_ylabel("Crews busy")
    ax.set_xlabel("Week of 2020 (each area has 2 crews)")
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.legend(frameon=False, ncol=3, loc="upper right")
    fig.tight_layout()
    fig.savefig(OUT / "crew_use_core30.pdf", bbox_inches="tight")
    plt.close(fig)


def sweep_rates():
    """Feasible share by job count, pooled over the 33 duration x seasonality cells."""
    from math import comb
    runs = [("Continuous, 4 exceptions", "results/feasibility_sweep_pocket_exceptions/cells.csv", AREA[1]),
            ("LTE, B11/C11 only", "results/feasibility_sweep_lte/cells.csv", AREA[2])]
    fig, ax = plt.subplots(figsize=(4.6, 2.5))
    n_axis = list(range(1, 21))
    ax.plot(n_axis, [100 * comb(98, n) / comb(120, n) for n in n_axis], color=MUTED, linewidth=1.2,
            linestyle=(0, (4, 3)), label="P(no always-blocked branch)")
    for label, path, color in runs:
        if not Path(path).exists():
            continue
        cells = rows(path)
        rate = [100 * sum(int(c["feasible"]) for c in cells if int(c["n_jobs"]) == n) /
                sum(int(c["repetitions"]) for c in cells if int(c["n_jobs"]) == n) for n in n_axis]
        ax.plot(n_axis, rate, color=color, linewidth=2, marker="o", markersize=3.5, label=label)
    ax.set_xlabel("Jobs per workload")
    ax.set_ylabel("Feasible workloads (%)")
    ax.set_xticks([1, 5, 10, 15, 20])
    ax.set_ylim(0, 100)
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.legend(frameon=False, fontsize=7)
    fig.tight_layout()
    fig.savefig(OUT / "sweep_rates.pdf", bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    gantt()
    crew_use()
    sweep_rates()
    print(sorted(p.name for p in OUT.iterdir()))
