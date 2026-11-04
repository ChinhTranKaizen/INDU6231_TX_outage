# Planned-topology results

These runs enforce line limits on the planned topology only, with no N-1. All figures are simulated generation cost in USD above the intact network ($432,762,743 over the full 8,736 hours), under the simplifications in [data.md](data.md). Both calendars in every comparison serve all load in every hour.

## Input validation (2026-10-19)

- All 36 instances passed hash, window, crew, conflict, witness-calendar and big-M checks. Regeneration is byte-identical, and a corrupted CSV fails validation.
- Nodal demand matches the three source area totals in every hour. Availability is finite, nonnegative and at most nameplate.
- Baseline dispatch serves all load at the first, peak and min/max net-load hours (residual below 4e-12 MW). With every generator disabled, the LP sheds the full load at VOLL.
- Screening the core case took 1,752 LPs and produced 46 start coefficients. The largest pair interaction is $2,424.29/h, for C31-1 with C31-2 in week 9.

## 10-job core case (`s42_j10_k2_narrow`)

Both network formulations reach the same representative-hour optimum (0% gap) and return the same calendar.

| Formulation | Binaries | Other vars | Rows | Preparation | MILP |
|---|---:|---:|---:|---:|---:|
| Individual-outage costs | 46 | 130 | 179 | screening | 0.006 s |
| Direct big-M network MILP | 46 | 16,706 | 8,915 | matrix build | 109.21 s |
| Exact weekly configurations | 46 | 716 | 322 | 7.01 s (586 sets, 1,758 LPs) | 0.010 s |

| Network evaluation | Individual-outage calendar | Network-coupled calendar | Saving |
|---|---:|---:|---:|
| Representative hours | $-140,618 | $-147,706 | $7,088 |
| All 8,736 hours | $97,474 | $89,712 | $7,762 (7.96%) |

The network-coupled calendar moves B33-1 from week 6 to 10, A15 from weeks 10-12 to 11-13, and AB2 from weeks 9-10 to 11-12. It takes A32-1 and A32-2 out together in weeks 7-8 and separates C31-1 from C31-2.

The representative model predicts a negative increment while the full-hour replay finds a positive one. Removing a branch can lower DC dispatch cost, so the sign alone signals no bug. Three hours per week misprice the absolute increment. The relative saving survives the full-hour replay, but the solver proves optimality for the representative-hour model only.

## 20 and 30 jobs (same seed, two crews, narrow windows)

`benchmark-sizes` ran only the configuration MILP. Preparing the joint costs takes far longer than solving the master problem.

| Jobs | Binaries | Weekly sets | Preparation | MILP | Individual calendar, full hours | Network calendar, full hours | Saving |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 20 | 99 | 3,126 | 38.62 s | 0.054 s | $48,094 | $24,577 | $23,518 |
| 30 | 147 | 5,809 | 73.94 s | 0.105 s | $284,488 | $250,337 | $34,151 |

Narrow windows leave at most 11 jobs eligible in any week, which keeps the enumeration small. Wide windows would grow it exponentially. Every calendar peaks at 100% AC loading with zero AC, HVDC or open-branch flow violation. The dispatch oracle raises an error above 1e-5 MW.

## Verification

- Every returned calendar satisfies windows, durations, crews and conflicts.
- Fixed-outage LPs reproduce the direct MILP optimum within $0.001. Row violations stay below 3e-11, and binary fractionality below 2e-15.
- Both formulations match exhaustive enumeration on a two-job case.

Files: `results/core10/` (direct MILP and comparison), `results/core10_configuration/`, `results/core20_configuration/`, `results/core30_configuration/` and the index `results/larger_case_benchmark.json`. Git ignores the per-week CSVs and configuration cost tables. Rerunning the commands regenerates them.
