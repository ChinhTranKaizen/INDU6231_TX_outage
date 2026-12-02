# AC feasibility of the DC calendars (`ac_check`)

Reproduce: `VECLIB_MAXIMUM_THREADS=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 .venv/bin/python -m rts_maintenance.ext_ac_check` (about 12 minutes on one core, shared machine). Outputs go to `results/extensions/ac_check/`: `summary.json` (`table` holds every number in the report table), `cases.csv` (one row per hour, outage set, dispatch and configuration) and `calendar_vs_intact.csv` (each calendar case minus the intact network at the same hour and dispatch rule).

## Method

- Polar Newton-Raphson AC power flow in numpy/scipy. Ybus from source `branch.csv` (R, X, charging B, off-nominal tap on the from side) and `bus.csv` (shunts: three 100 MVAR reactors at 106, 206, 306).
- Active setpoints: the DC dispatch of the same hour and outage set (ordinary `Dispatch` LP, or preventive N-1 `SecurityDispatch` with the four default exceptions). HVDC enters as fixed lossless injections.
- Reactive load: constant power factor per bus, Q = P x MVAR Load / MW Load.
- PV buses: buses with a unit at positive DC output, plus the three synchronous condensers, at the source `V Setpoint`, inside summed `QMax`/`QMin`. PV to PQ one bus at a time (MATPOWER `enforce_q_lims=2`) with a ten-step Q ramp. PQ to PV when the voltage is on the wrong side of the setpoint (at most 3 times per bus).
- Slack: bus 113 (source Ref) takes all losses. Sensitivities: `loss_adjusted` re-solves the DC LP with AC losses as nodal demand until bus 113 is back within 1 MW of its DC setpoint. `all_available` lets every available unit regulate voltage.
- Non-convergence: a 12-step bisection reports the largest uniform scale of load, generation and HVDC that converges.
- Checks: voltage outside 0.95-1.05 pu, max(|S_from|, |S_to|) above the continuous rating (MVA), losses (MW).

## Hours checked (hour index, source-local time, no DST)

1. Core 10-job network-aware calendar (`results/core10_configuration/calendar.csv`): min, median and peak net-load representative hour of each of the 9 weeks with outages (27 cases), ordinary dispatch.
2. Four-exception N-1 calendar (`results/n_minus_one_pocket_exceptions/core10/calendar.csv`): same hours for its 10 outage weeks (30 cases), with preventive and with ordinary dispatch.
3. The 20 pocket hours 4790-5727 (`results/feasibility_sweep/security_certificate.json`), intact network, both dispatches.
4. Reference: all 156 representative hours on the intact network, and the intact network at every calendar hour.

## Validation

- At the 27 buses without generators, the source's solved voltages reproduce -P_d and -Q_d within 0.009 MW and 0.072 MVAR.
- Driven by the injections the source solution implies, the solver returns the source voltages within 6e-6 pu and 0.0006 degrees (4 iterations).
- Loss bookkeeping: the sum of branch losses equals the sum of bus injections to 1e-9 MW.

## Results (primary configuration)

| Case set | Cases | Converged | All units on | V<0.95 | V>1.05 | Over rating | Min V (pu) | Losses (MW) |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Intact, 156 representative hours | 156 | 110 | 155 | 39 | 109 | 73 | 0.714 | 52-202 |
| Network calendar, ordinary dispatch | 27 | 14 | 27 | 3 | 14 | 14 | 0.900 | 59-187 |
| Secure calendar, preventive dispatch | 30 | 30 | 30 | 5 | 30 | 16 | 0.800 | 59-122 |
| Secure calendar, ordinary dispatch | 30 | 15 | 30 | 3 | 15 | 14 | 0.900 | 59-187 |
| Pocket hours, intact, ordinary | 20 | 0 | 20 | - | - | - | - | - |
| Pocket hours, intact, preventive | 20 | 19 | 20 | 19 | 19 | 13 | 0.796 | 142-182 |

No case meets every limit, the intact network included. Findings:

- The violations belong to the DC dispatch and the source data. The 106-110, 206-210, 306-310 cables carry 246 MVAR of charging against a 175 MVA rating and push buses above 1.05 pu at light load. At peak net load the DC dispatch leaves too few units online to hold voltage, so 46 intact hours diverge, at a solvable load scale of 0.84 to 0.9998 (median 0.93). With every available unit regulating, 155 of 156 converge.
- Calendar against intact at the same hour and dispatch (network calendar, primary configuration): 13 of 27 pairs converge in both. The outages add an overload in 3 pairs (A10, B10, C27, C6) and add no bus below 0.95 pu. Losses change by -38 to +41 MW. One hour starts diverging and one stops. With every unit regulating, all 27 converge, 8 gain an overload (AB1, C10, C27, C6, CB-1) and losses change by -29 to +38 MW.
- Pocket hours: the ordinary DC dispatch leaves the bus-207 CTs at 0 MW and imports the whole 207/208 load. No hour converges (solvable scale 0.85-0.997, median 0.89). With every unit on, bus 207 drops to 0.742 pu and B12-1 exceeds its rating in 14 hours. The preventive dispatch runs the 207 CTs at 40-58 MW and converges in 19 hours, with bus 207 or 307 still down to 0.796 pu.

## Limits and open items

- The preventive LP lands on different vertices for different topologies, so the secure-calendar-minus-intact comparison mixes a commitment change with the outage effect (one intact preventive hour reaches 2.8 pu once every regulator sits at its absorbing limit). Read those deltas with care.
- In 10 intact and 3 secure-calendar cases a unit stays at a Q limit with its voltage more than 0.01 pu on the wrong side of the setpoint. The PV/PQ switching heuristic may have settled on a low-voltage solution there.
- No AC N-1 contingency check, no transformer tap or reactor switching, no converter reactive model, no AC-OPF redispatch. A verdict on whether the calendars are AC feasible needs an AC-aware dispatch, which this check does not provide.
