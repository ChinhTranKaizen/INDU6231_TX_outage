# Corrective N-1 with priced exposure

Code: `rts_maintenance/ext_corrective_n1.py` (`CorrectiveDispatch`, `CorrectiveConfigurationModel`).
Results: `results/extensions/corrective_n1/summary.json`. LaTeX: `report/extensions/corrective_n1.tex`.
Reproduce: `python -m rts_maintenance.ext_corrective_n1 all` (about 4 minutes on one core).

## Model

One base dispatch per hour on planned topology S, continuous ratings, base shedding allowed at VOLL.
Every in-service AC branch k may fail (no exceptions). After failure k, generation and HVDC stay fixed
except bus load shedding r_nk >= 0 (cost VOLL) and generator runback u_nk >= 0 (free, needed to balance islands).
Post-contingency flows use the planned-topology PTDF and LODF with LTE ratings. For a bridge k, shedding and runback
must drive the bridge flow to zero, which balances both islands (replaces the zero-flow rule P2).

Objective per hour: generation cost + VOLL * base shed + sum_k rho_k * VOLL * sum_n r_nk,
rho_k = Perm OutRate_k / 8760 (outages/year to probability per hour), VOLL = 10,000 USD/MWh.
Contingency blocks and flow rows enter by constraint generation, which yields the exact LP optimum.

## Assumptions

- One hour of shedding charged per failure. Repair times in branch.csv are 10, 11 or 35 h for the 26 studied
  branches; charging until repair scales exposure by that factor.
- Hours: peak-demand hour 5726 (2020-08-26 14:00, source-local time, no DST) plus the 156 representative hours
  (weights sum to 8,736 h). Calendar totals also priced on every hour of each week with an outage.
- Runback is free; no upward redispatch after a failure.

## Key numbers

- The 22 always-blocked branches: expected exposure increment 22 to 278 USD/h at peak, 12 to 69 USD/h annual average.
  At peak they expose 42 to 207 MW to the loss of the remaining line. 16 of 22 have zero ordinary dispatch increment at peak.
- Budget on exposure increment, every sampled hour: 50 USD/h -> 10 of 22 maintainable; 100 -> 17; 200 -> 20; 500 -> 22.
  Cap on rise in conditional shed: 100 MW -> 11; 150 MW -> 18; 300 MW -> 22.
- Intact network: 1.10M USD/yr expected shedding plus 0.23M USD/yr preventive redispatch (representative hours),
  against 29.97M USD for the four-exception preventive secure calendar.
- Core 10-job calendars, full corrective cost over all hours of outage weeks: corrective MILP 189,323 USD;
  ordinary network MILP 185,157 USD; preventive four-exception MILP 143,975 USD.
  On representative hours the corrective MILP wins (-24,229 vs -18,514 vs +10,471 USD).

## Verification

LODF-free recheck of every post-contingency state (fresh topology, direct DC solve) for all 27 peak states and the
39 representative states of the corrective calendar: max overload 2.3e-11 MW, max island imbalance 2.2e-11 MW.
MILP objective matches the replay to 0.05 USD. Ordinary full-year replay of the corrective calendar: feasible,
zero shedding, 102,029 USD above intact.
