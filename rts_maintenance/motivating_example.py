"""Outage interactions quoted in the report introduction (A25 pair, C29), on representative hours.

Each figure is the representative-hour weighted mean of the outage's dispatch-cost increment over
the intact network, in USD per hour of the week.

    python -m rts_maintenance.motivating_example
"""
import json
from collections import defaultdict
from pathlib import Path

from .power import Dispatch

OUTPUT = Path("results/motivating_example.json")


def main(processed="data/processed"):
    d = Dispatch(processed)
    weeks = defaultdict(list)
    for r in d.reps:
        weeks[int(r["week"])].append((int(r["hour_index"]), int(r["weight_hours"])))

    def increment(week, outages):
        hours = weeks[week]
        total = sum(w * (d.solve(h, outages, allow_shedding=False)["objective_usd_per_hour"]
                         - d.solve(h, allow_shedding=False)["objective_usd_per_hour"])
                    for h, w in hours)
        return total / sum(w for _, w in hours)

    a25 = {w: {"A25-1": increment(w, ("A25-1",)), "A25-2": increment(w, ("A25-2",)),
               "both": increment(w, ("A25-1", "A25-2"))} for w in sorted(weeks)}
    c29 = {w: increment(w, ("C29",)) for w in sorted(weeks)}
    best = min(c29, key=c29.get)
    out = {"unit": "USD per hour, representative-hour weighted mean over the week",
           "a25_week16": a25[16], "a25_max_both_week": max(a25, key=lambda w: a25[w]["both"]),
           "a25_max_both_usd_per_hour": max(v["both"] for v in a25.values()),
           "c29_most_negative_week": best, "c29_most_negative_usd_per_hour": c29[best],
           "a25_by_week": a25, "c29_by_week": c29}
    OUTPUT.write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if not k.endswith("by_week")}, indent=1))


if __name__ == "__main__":
    main()
