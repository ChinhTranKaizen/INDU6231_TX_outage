# Validation results

Validated locally on 2026-10-19 with Python 3.12.14, NumPy 2.3.5, and SciPy 1.17.0. These results describe the data implementation, not optimized maintenance schedules.

## Completed checks

- All 36 generated instances passed input-hash, identity, window, eligible-start, crew-calendar, conflict, feasibility-witness, and fixed-network big-M checks.
- All 15 automated tests passed, with no skipped tests in the validated run.
- Repeated generation produced byte-identical instance files. Deliberately corrupted inputs were rejected.
- Job sets are nested by size within a seed. Crew comparisons hold the job inputs constant; wide windows contain narrow windows.
- Every two-crew case has three parallel-circuit candidates with a certified complete calendar allowing overlap. One-crew cases correctly prohibit these within-area overlaps.
- All 8,736 hourly nodal demand vectors conserve their three source area loads. Availability is finite, nonnegative and no greater than nameplate.
- The four baseline dispatch checks (first hour, peak total demand, minimum/maximum net load, with duplicates removed) solved without shedding. Their largest equality residual was below 4e-12 MW.
- A test disabling every generator shed exactly the full load and incurred the corresponding VOLL penalty. The HVDC transfer and angle variables did not create energy.

## Core single-outage screen

Instance: `s42_j10_k2_narrow`.

- 1,752 dispatch LPs solved.
- 520 weekly individual-outage coefficients generated.
- 46 valid start coefficients generated, summing all occupied weeks.
- Maximum equality residual: 2.56e-10 MW.
- 28 of 36 pair-screen observations had an absolute interaction exceeding $1/hour.
- Largest absolute interaction: $2,424.29/hour for C31-1 and C31-2, week 9, source hour index 1379.

The signed interaction in that observation is $2,424.29/hour. It measures joint cost minus the two individual costs plus the intact-network cost. This is a pair-only electrical-state comparison, not a claimed saving from an optimized calendar. No artificial financial penalty was added to manufacture this interaction.

## Work following the initial data-stage validation

- The maintenance scheduling MILPs, incumbent/bound reporting and all-hour replays are now completed for the first case; see optimization_results.md and formulation.md.
- An executable CPLEX `.mod` model. The exported `.dat` is generated from checked arrays but has not been compiled in OPL.
- Larger-instance optimization and improved temporal representation remain future work.
- N-1 security, storage, unit commitment and islanding, which are outside the baseline assumptions.
- Independent operational realism of the synthetic maintenance durations and windows.

The repository includes a CI workflow. Its remote result is separate from this local validation record.
