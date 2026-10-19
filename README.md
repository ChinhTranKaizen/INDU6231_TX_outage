# Transmission maintenance scheduling on RTS-GMLC

This INDU 6231 project studies when pricing transmission outages individually gives a different maintenance schedule from accounting for simultaneous outages in a DC dispatch model.

The first implementation prepares the data. It does not yet optimize the maintenance calendar. The scheduling MILP, greedy scheduling heuristic, and full-hour evaluation of optimized schedules are next steps.

## What is ready

- A checksum-verified snapshot of the public RTS-GMLC sources at revision `3ece0d3725c844056132393ee252b3083dd4eab4`.
- Normalized inputs for 73 buses, 120 AC branches, 158 generator records, and one simplified HVDC transfer.
- Actual day-ahead hourly demand and available generation profiles, with documented dispatch simplifications.
- 36 synthetic maintenance instances: seeds 42/43/44, 10/20/30 jobs, 1/2 crews per area, and narrow/wide windows.
- A feasible maintenance calendar and valid path-based big-M bounds for every instance.
- A fixed-outage DC dispatch LP for checking inputs and deriving individual-outage costs.
- Screened costs and an OPL `.dat` export for `s42_j10_k2_narrow`.

The grid and profiles come from RTS-GMLC. Maintenance jobs, durations, windows, crew allocations, and work-access exclusions are synthetic. None are historical outage records. Financial figures are simulated operating costs under the simplified model.

## Run from the repository root

Use Python 3.11 or newer. The validated environment used Python 3.12 and the package versions in `requirements.txt`.

```bash
python -m venv .venv
# Activate .venv using the command appropriate for your shell.
python -m pip install -r requirements.txt
python -m rts_maintenance fetch
python -m rts_maintenance prepare
python -m rts_maintenance suite
python -m rts_maintenance smoke
python -m rts_maintenance screen
python -m rts_maintenance export-opl
python -m unittest discover -s tests -v
```

`fetch` requires internet access. Later commands use local source files. Source files and processed hourly arrays are regenerated rather than committed. Generated maintenance instances and core screening results are included for inspection.

To validate an instance:

```bash
python -m rts_maintenance validate data/instances/s42_j10_k2_narrow
```

To derive coefficients for another case, run `screen --instance PATH --output NEW_SCREENING_PATH`. To export it, supply the same instance and screening paths to `export-opl`.

## Read these first

- [Data design and assumptions](docs/data_design.md)
- [Data dictionary and model mapping](docs/data_dictionary.md)
- [Validation results](docs/validation_results.md)
- [Instance index](data/instances/index.csv)
- [Core 10-job inputs](data/instances/s42_j10_k2_narrow/jobs.csv)
- [Upstream notice and attribution](THIRD_PARTY_RTS_GMLC_NOTICE.md)

## Interpretation limits

A feasible reference calendar proves scheduling feasibility, not optimality, zero shedding, or N-1 security. Core cases preserve a connected AC network even if all selected jobs are out; islanding studies are a separate extension. The three-hour weekly approximation must be checked against all modeled hours after schedules are optimized.

This is an educational implementation. The source documentation and the explicit assumptions in `docs/data_design.md` define its scope.
