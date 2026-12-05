# Planned-topology results

These runs enforce line limits on the planned topology only, with no N-1. All figures are simulated generation cost in USD above the intact network ($432,762,743 over the full 8,736 hours), under the simplifications in [data.md](data.md). Both calendars in every comparison serve all load in every hour.

## Input validation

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

The representative model predicts a negative increment while the full-hour replay finds a positive one. Removing a branch can lower DC dispatch cost, so the sign alone signals no bug. Three hours per week misprice the absolute increment. On this instance the saving survives the full-hour replay, but it does not generalize (next sections).

## 20 and 30 jobs (same seed, two crews, narrow windows)

`benchmark-sizes` ran only the configuration MILP. Preparing the joint costs takes far longer than solving the master problem.

| Jobs | Binaries | Weekly sets | Preparation | MILP | Individual calendar, full hours | Network calendar, full hours | Saving |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 20 | 99 | 3,126 | 38.62 s | 0.054 s | $48,094 | $24,577 | $23,518 |
| 30 | 147 | 5,809 | 73.94 s | 0.105 s | $284,488 | $250,337 | $34,151 |

Narrow windows leave at most 11 jobs eligible in any week, which keeps the enumeration small. Wide windows would grow it exponentially. Every calendar peaks at 100% AC loading with zero AC, HVDC or open-branch flow violation. The dispatch oracle raises an error above 1e-5 MW.

## Twelve 10-job instances (`sensitivity`)

Seeds 42/43/44, one or two crews per area, narrow or wide windows, all priced on representative hours and replayed on all 8,736 hours (`results/sensitivity/summary.json`). On representative hours the network-aware MILP beats or ties the separable MILP in all 12 instances, as its optimality guarantees. Over the full year it wins in 6, ties in 1 and loses in 5. The mean full-year saving is $3.1k and the median $60. A one-pass rule (EDD or separable greedy, `results/heuristics/`) beats the network-aware MILP over the full year in 5 of 12 instances. The core case above sits among the favorable instances.

## Full-hour pricing (`full-hour`)

Pricing every weekly set on all 168 hours of its week makes the configuration MILP exact on the full year. On the six narrow 10-job instances (`results/sensitivity_full_hour/summary.json`):

- The coupling saving (full-hour separable minus full-hour network-aware calendar) is $0 to $7.8k a year, under 0.01% of annual cost.
- The pricing gain (representative-hour network-aware calendar minus full-hour network-aware calendar) is $4.9k to $95.9k a year.

Pricing more hours is worth more than pricing outages together. The lazy pricing scheme in `rts_maintenance/ext_hour_generation.py` certifies the same optima with a fraction of the LPs (`results/extensions/hour_generation/`).

## Verification

- Every returned calendar satisfies windows, durations, crews and conflicts.
- Fixed-outage LPs reproduce the direct MILP optimum within $0.001. Row violations stay below 3e-11, and binary fractionality below 2e-15.
- Both formulations match exhaustive enumeration on a two-job case.

Files: `results/core10/` (direct MILP and comparison), `results/core10_configuration/`, `results/core20_configuration/`, `results/core30_configuration/`, the index `results/larger_case_benchmark.json`, `results/sensitivity/`, `results/sensitivity_full_hour/` and `results/heuristics/`. Git ignores the per-week CSVs and configuration cost tables. Rerunning the commands regenerates them.
