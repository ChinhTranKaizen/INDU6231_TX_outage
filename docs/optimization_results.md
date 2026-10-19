# First optimization results

Instance: s42_j10_k2_narrow. Ten mandatory jobs, two crews per area, one to three weeks per job, and zero permitted shedding. These are simulated operating costs for the specified RTS-GMLC approximation, in USD. The modeled horizon has 8,736 hours; the last 48 hours of leap-year 2020 are excluded as documented in data_design.md.

## Solvers

Both network formulations reached the same representative-hour optimum, with a reported zero MIP gap. The returned calendars are identical.

| Formulation | Start binaries | Other variables | Constraints | Preparation | MILP solve |
|---|---:|---:|---:|---:|---:|
| Individual-outage costs | 46 | 130 | 179 | Existing single-outage screening | 0.006 s |
| Direct network-coupled MILP | 46 | 16,706 | 8,915 | Network matrix construction | 109.21 s |
| Exact weekly configurations | 46 | 716 | 322 | 7.01 s | 0.010 s |

The configuration version prices 586 whole weekly outage sets using 1,758 representative-hour dispatch LPs. Its 586 configuration variables may be continuous; binary starts force a unique actual set. Enumeration is practical here but grows exponentially. These recorded times are illustrative for this environment, not general performance guarantees.

Only weeks 5–17 have maintenance decisions, so the direct model needs 39 representative-hour dispatch blocks. Costs of all other weeks are constant. Optimization uses thousands of USD above the intact-network baseline; output files convert back to USD.

## Consistent network evaluation of both calendars

The table evaluates both returned calendars using the joint network model. The individual-outage model's own predicted cost is not used as its realized network cost.

| Evaluation basis | Individual-outage calendar | Network-coupled calendar | Cost reduction |
|---|---:|---:|---:|
| Representative-hour incremental cost | $-140,618.03 | $-147,705.58 | $7,087.55 |
| All-hour incremental cost | $97,473.50 | $89,711.74 | $7,761.76 |
| All-hour load shedding | 0 MWh | 0 MWh | Both serve all demand |

All-hour intact-network cost is $432,762,743.42. The realized network-aware saving is about 7.96% of the incremental maintenance cost in this particular case.

The individual-outage objective predicts $-84,369.85 for its own calendar and $-81,929.74 for the network-aware calendar. Thus its preferred calendar differs from the network objective's preferred calendar.

## Temporal aggregation limitation

The representative-hour model predicts a negative cost increment relative to the intact grid, whereas full-hour evaluation finds a positive increment. Removing branches can reduce dispatch costs in a DC switching model, so a negative increment is not itself an implementation error. Here the sign reversal shows that three net-load representatives per week are too crude for estimating the absolute maintenance increment accurately.

The approximately $7,762 relative improvement survives full-hour replay, but neither calendar is certified optimal for the full-hour objective. A stronger time representation, such as more hours selected with spatial congestion information, is needed before making broader quantitative claims.

## Network-aware calendar

| Job | Branch | Crew area | Start week | Finish week |
|---|---|---:|---:|---:|
| J001 | A32-1 | 1 | 7 | 8 |
| J002 | A32-2 | 1 | 7 | 8 |
| J003 | B33-1 | 2 | 10 | 10 |
| J004 | B33-2 | 2 | 10 | 11 |
| J005 | C31-1 | 3 | 6 | 7 |
| J006 | C31-2 | 3 | 11 | 12 |
| J007 | A15 | 1 | 11 | 13 |
| J008 | C15 | 3 | 11 | 13 |
| J009 | AB2 | 2 | 11 | 12 |
| J010 | CA-1 | 1 | 16 | 17 |

Relative to the individual-outage calendar, B33-1 moves from week 6 to week 10, A15 moves from weeks 10–12 to 11–13, and AB2 moves from weeks 9–10 to 11–12. The remaining jobs retain their intervals. The model intentionally allows A32-1 and A32-2 to be maintained concurrently in weeks 7–8, while it separates C31-1 and C31-2.

## Verification

- All returned intervals satisfy job windows, durations and area crew capacities.
- Direct-model row violation is below 3e-11; binary fractionality is below 2e-15.
- Independent fixed-outage representative-hour LPs reproduce the direct optimum within $0.001.
- Both calendars are feasible with zero shedding in every one of the 8,736 modeled hours.
- Both formulations agree with exhaustive enumeration in a separate two-job test.
- A fixed ten-job calendar agrees with the independent dispatch oracle, and disabling all generation makes the hard-service model infeasible.
- All 18 automated tests passed, with no skips in the recorded local run.

Raw solver records, calendars and weekly evaluations are in results/core10 and results/core10_configuration. The full mathematical model and reasons for the modeling choices are in formulation.md.
