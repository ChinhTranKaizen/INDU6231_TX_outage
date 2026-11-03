# Transmission maintenance scheduling on RTS-GMLC

This INDU 6231 project studies when pricing transmission outages individually gives a different maintenance schedule from accounting for simultaneous outages in a DC dispatch model.

The implementation prepares the data and solves a 10-job maintenance calendar with SciPy/HiGHS. It compares individual-outage costing with a network-coupled MILP, verifies an exact weekly-configuration reformulation, and evaluates both calendars on all 8,736 modeled hours. A greedy scheduling heuristic remains a possible extension.

## What is ready

- A checksum-verified snapshot of the public RTS-GMLC sources at revision `3ece0d3725c844056132393ee252b3083dd4eab4`.
- Normalized inputs for 73 buses, 120 AC branches, 158 generator records, and one simplified HVDC transfer.
- Actual day-ahead hourly demand and available generation profiles, with documented dispatch simplifications.
- 36 synthetic maintenance instances: seeds 42/43/44, 10/20/30 jobs, 1/2 crews per area, and narrow/wide windows.
- A feasible maintenance calendar and valid path-based big-M bounds for every instance.
- A fixed-outage DC dispatch LP for checking inputs and deriving individual-outage costs.
- Screened costs and an OPL `.dat` export for `s42_j10_k2_narrow`.
- Direct and exact-configuration network scheduling MILPs, with hard load service by default.
- Optimal 10-job calendars, solver bounds and full-hour comparisons in `results/`.
- Optional preventive AC-branch N-1 constraints, with four documented contingency exceptions (B11, C11, B12-1, B13-2), a full-hour secure 10-job calendar, and preserved B11/C11-only and strict-security history.
- A daily geometric job generator and a completed 66,000-workload feasibility sweep under the earlier B11/C11 policy. All cases are infeasible by a validated universal security certificate; full daily scheduling MILPs were not needed or claimed. That certificate does not hold under the current four-exception policy.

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

Solve the core case (the direct MILP took about 109 seconds in the recorded run):

```bash
python -m rts_maintenance optimize --time-limit 120 --full-hours
```

The exactly equivalent weekly-configuration reformulation was much faster for this small case:

```bash
python -m rts_maintenance optimize-configurations --time-limit 120 --full-hours
```

The direct comparison command requires preceding screening; the configuration formulation only requires prepared data and an instance. They prohibit load shedding unless `--allow-shedding` is explicitly set. The default time limit applies to each MILP solve, not preprocessing or full-hour validation. The OPL export remains data only; no CPLEX `.mod` is implemented.

Add preventive security with the four documented contingency exceptions:

```bash
python -m rts_maintenance audit-security
python -m rts_maintenance optimize-configurations --n-minus-one --full-hours
```

B11, C11, B12-1 and B13-2 are excluded only as additional contingencies; they keep their normal ratings and planned-outage feasibility requirements. B11 and C11 are the sole links to buses 207 and 307. B12-1 and B13-2 are the two lines into the 207/208 load pocket. With all four excepted, the baseline passes N-1 in all 8,736 hours and the 10-job secure calendar passes its full-hour replay. Those four branches carry no N-1 protection, and the earlier sweep certificate no longer applies. Results are in `results/n_minus_one_pocket_exceptions/`. The B11/C11-only policy (20 failing hours, `results/n_minus_one_exceptions/`) and the strict 120-branch set (172 failing hours, `--strict-contingencies`) remain as history. See [the exception reasons, consequences and security formulation](docs/n_minus_one.md).

Run the same exact formulation on the larger nested cases, including full-hour line-limit audits:

```bash
python -m rts_maintenance benchmark-sizes --jobs 20 30 --time-limit 120
```

This command prepares missing screening coefficients, solves both calendar methods, and replays their schedules on every modeled hour. The 20-job coefficients can be filtered exactly from the verified unchanged 30-job prefix. The MILP time limit does not include the joint-dispatch preprocessing or replay.

`fetch` requires internet access. Later commands use local source files. Source files and processed hourly arrays are regenerated rather than committed. Generated maintenance instances and core screening results are included for inspection.

To validate an instance:

```bash
python -m rts_maintenance validate data/instances/s42_j10_k2_narrow
```

To derive coefficients for another case, run `screen --instance PATH --output NEW_SCREENING_PATH`. To export it, supply the same instance and screening paths to `export-opl`.

Generate a daily random workload and the agreed study grid:

```bash
python -m rts_maintenance experiment-grid
python -m rts_maintenance generate-daily --jobs 10 --mean-days 9 --seasonal-percent 30 \
  --output data/experiments/example_s42_n10_m9_x30
```

The new daily files are not compatible with the existing weekly optimizers. They do not imply an optimized or feasible calendar. See [the daily study design](docs/feasibility_study.md).

Run the completed full-hour feasibility classification sweep under its B11/C11 policy and generate its figures:

```bash
python -m pip install -r requirements-plots.txt
python -m rts_maintenance sweep --config configs/feasibility_study_b11_c11.json --repetitions 100 --plots
```

The default `configs/feasibility_study.json` uses the four-exception policy. The sweep runner refuses it, since the capacity-cut certificate no longer exists and a daily network MILP is not implemented.

The sweep sampled 66,000 workloads (660 cells x 100 repetitions), all infeasible under the unchanged security rules. The runner uses a universal capacity-cut certificate and independently validates it with LPs; it does not claim to solve 66,000 full network MILPs. [Results, heatmaps and reproduction details](docs/feasibility_sweep_results.md).

## Read these first

- [Data design and assumptions](docs/data_design.md)
- [Data dictionary and model mapping](docs/data_dictionary.md)
- [Validation results](docs/validation_results.md)
- [Scheduling formulation and decisions](docs/formulation.md)
- [First optimization results](docs/optimization_results.md)
- [Larger-case benchmarks and flow-limit checks](docs/larger_cases.md)
- [Preventive N-1 constraints and baseline supply limitations](docs/n_minus_one.md)
- [Daily geometric feasibility-study design](docs/feasibility_study.md)
- [Completed 66,000-workload sweep and heatmaps](docs/feasibility_sweep_results.md)
- [Instance index](data/instances/index.csv)
- [Core 10-job inputs](data/instances/s42_j10_k2_narrow/jobs.csv)
- [Upstream notice and attribution](THIRD_PARTY_RTS_GMLC_NOTICE.md)

## Interpretation limits

A feasible reference calendar proves scheduling feasibility, not optimality, zero shedding, or N-1 security. Core cases preserve a connected AC network even if all selected jobs are out; the optional N-1 mode also checks islanding caused by an additional failure. The original optimized calendars both serve load in every modeled hour under their planned topologies. Their optimality certificates apply to the representative-hour model, not the full-hour objective. The three-hour approximation materially misestimates absolute maintenance cost in the first run; see the optimization results before using its cost estimates.

This is an educational implementation. The source documentation and the explicit assumptions in `docs/data_design.md` define its scope.
