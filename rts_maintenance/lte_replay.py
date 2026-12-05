"""Replay the four-exception secure 10-job calendar under the LTE rating policy.

The calendar comes from results/n_minus_one_pocket_exceptions/core10/calendar.csv. The replay
checks preventive N-1 (B11 and C11 excepted, long-term emergency post-contingency ratings) in all
8,736 hours and prices the calendar's increment against the intact, non-secure baseline, as the
four-exception evaluation does. It does not re-optimize the calendar.

    python -m rts_maintenance.lte_replay
"""
import csv
import json
from pathlib import Path

from .scheduling import ScheduleModel
from .security import SecurityDispatch

CALENDAR = Path("results/n_minus_one_pocket_exceptions/core10/calendar.csv")
OUTPUT = Path("results/n_minus_one_lte/core10/full_hour_replay.json")
EXCEPTIONS = ["B11", "C11"]


def main(processed="data/processed"):
    starts = {r["job_id"]: int(r["start_week"]) for r in csv.DictReader(open(CALENDAR))}
    model = ScheduleModel(network=False, n_minus_one=True, contingency_exceptions=EXCEPTIONS, processed=processed)
    model.d = SecurityDispatch(processed, contingency_exceptions=EXCEPTIONS, post_contingency_rating="lte")
    model.oracle_cache, model.baseline_cache = {}, {}
    result = model.evaluate(starts, full_hours=True, progress=True)
    result.pop("weekly")
    result.update(calendar=str(CALENDAR), contingency_exceptions=EXCEPTIONS, post_contingency_rating="lte")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, indent=1))
    print(json.dumps({k: result[k] for k in ("incremental_cost_usd", "baseline_cost_usd", "shed_mwh")}))


if __name__ == "__main__":
    main()
