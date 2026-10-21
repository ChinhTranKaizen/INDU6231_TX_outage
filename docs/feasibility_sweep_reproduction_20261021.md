# Feasibility sweep reproduction — 21 October 2026

Reproduced the current default branch at `a36bfd2933c99f4d5b6cdc308514bd63a87316a5`, using files obtained through the GitHub connection. The agreed experiment and electrical assumptions are unchanged. No further contingency exceptions, supply or load changes, duration clipping, resampling, or weekly rounding were introduced.

## Results and exact comparisons

| Quantity | Reproduced result |
|---|---:|
| Parameter cells | 660 |
| Repetitions per cell | 100 |
| Workloads / sampled job records | 66,000 / 693,000 |
| Feasible / infeasible / unresolved | 0 / 66,000 / 0 |
| Every individual cell | 0 feasible, 100 infeasible, 0 unresolved |
| Full network scheduling MILP solves in the sweep | 0 |
| Aggregate supply LP solves in the sweep | 1 |
| Preventive dispatch LP solves in the sweep | 2 constraint-generation iterations at one witness hour |
| Separate full baseline audit | 8,716 feasible hours; 20 infeasible hours out of 8,736 |
| Separate representative baseline audit | 156 feasible hours out of 156 |
| Unit/integration tests | 35 passed, zero failures or skips |

The regenerated [660-cell table](../results/feasibility_sweep/cells.csv), [security certificate](../results/feasibility_sweep/security_certificate.json), both PNG heatmaps, and the feasibility SVG match their published Git blob hashes exactly. Therefore the per-cell sampled job stream hashes and repetition-ordered window failure masks also match. The run summary matches in every field except measured elapsed time. Cell-table SHA-256:

```text
c20c6f0248ad87a69444e80c0f04cc16813f4db76256e5106817a947e51a2574
```

The window-diagnostic SVG committed in `a36bfd2` ends partway through an XML element at 73,691 bytes. It is replaced with the complete regenerated SVG. Both regenerated SVGs parse as valid XML; the corresponding PNG is unchanged.

## Classification method and obstruction

These are **certificate-based infeasibility classifications**, not 66,000 scheduling MILP solves. For each hour, a necessary supply bound is evaluated for buses 207–208. All four maintenance patterns on the two boundary branches are enumerated, including the base state and each permitted remaining boundary contingency. Even the best pattern guarantees at most 175 MW of imports. Internal maintenance cannot increase local generation or this import bound. There is no HVDC link across this cut.

At hour index 4839 (day 202), demand is 296 MW and local available generation is at most 110 MW. Failure of either B12-1 or B13-2 leaves at most 175 MW of imports. Thus `296 > 110 + 175`, an unavoidable 11 MW shortfall. Maintaining one boundary branch leaves zero imports after failure of the other; maintaining both leaves zero imports in the base state. Rescheduling cannot remove the obstruction. The optimistic aggregate supply LP and the preventive network dispatch LP both confirm witness infeasibility.

The independent baseline audit actually re-solved preventive dispatch across all 8,736 hours, using 8,754 LP iterations. Its 20 failed hour indices exactly equal those identified by the cut certificate. The representative audit used 163 LP iterations and passed all 156 selected hours. These separate audits are recorded independently from sweep solve counts; representative-hour success is not full-hour validation.

B11/C11 remain eligible planned maintenance branches with ordinary limits and feasibility requirements. Only their additional unplanned failures are excluded. Preventive generation and the existing ±100 MW controllable HVDC transfer remain fixed across contingency scenarios. All other AC branch contingencies, including islanding contingencies, retain the existing treatment.

## Separate duration/window diagnostic

2,106 workloads contain at least one duration exceeding that job's allowed window. This overlaps the 66,000 network-certified failures and must not be added to them. A workload that passes this diagnostic has not been proved crew-feasible or electrically feasible.

| Seasonal probability | Cells | Network-infeasible workloads | Duration/window-infeasible workloads | Window failure rate at n=20, mean=30 days |
|---|---:|---:|---:|---:|
| 15% | 220 | 22,000 | 356 | 12% |
| 30% | 220 | 22,000 | 661 | 23% |
| 45% | 220 | 22,000 | 1,089 | 39% |

The maximum sampled duration is 265 days. All long draws remain in the denominator. Durations use the positive-integer geometric distribution with p=1/mean; the existing four random streams and seeds 10000–10099 preserve common-random-number comparisons across n, mean and seasonal probability.

![Full-hour feasibility](../results/feasibility_sweep/feasibility_heatmaps.png)

![Separate duration/window diagnostic](../results/feasibility_sweep/window_infeasibility_heatmaps.png)

## What is needed for scheduling sensitivity

The annual baseline obstruction dominates every workload under the unchanged assumptions. Increasing repetitions or changing maintenance dates cannot produce nonzero annual feasibility. A future study would first need an explicitly justified resource or network change that removes the shortfall, followed by a new baseline audit of every hour and included contingency. For example, 11 MW of additional available supply inside this cut would close its strongest aggregate deficit, but that alone does not prove DC network security or sufficient maintenance flexibility. A new connection or revised line capacities would similarly require electrical validation. Changes to load service or the contingency set would define a different experiment and require an explicit scope decision; none were applied here.

Once the baseline passes, a general daily scheduling model must be implemented, retaining the 364-day horizon, all 8,736 hours, mandatory nonpreemptive jobs, individual windows, area crew capacities and preventive security. The current sweep deliberately stops if its universal certificate is unavailable; legacy weekly optimizers cannot establish daily feasibility. A future solver must distinguish proven feasible schedules, proven infeasibility and unresolved solves.

## Reproduction evidence

All 14 source files passed their pinned checksums at RTS-GMLC revision `3ece0d3725c844056132393ee252b3083dd4eab4`. Preparation produced 73 buses, 120 AC branches including transformers, 158 generator records and 8,736 modeled hours. Python 3.12.14, NumPy 2.3.5, SciPy 1.17.0 and Matplotlib 3.10.8 were used. Sweep certificate validation and sampling took 13.38 seconds, excluding plots; the separate full-hour baseline audit took 52.69 seconds. These times do not measure full daily scheduling MILPs.

The requested installation, fetch, prepare, sweep and test commands succeeded. The legacy `suite` command regenerated 36 benchmark instances for the integration tests; these instances are separate from the daily random workloads.

- [Verification, artifact hashes and exact commands](../results/reproduction_20261021/verification.json)
- [New sweep summary](../results/reproduction_20261021/sweep_summary.json)
- [Independent full-hour baseline audit](../results/reproduction_20261021/baseline_full_hour_audit.json)
- [Independent representative baseline audit](../results/reproduction_20261021/baseline_representative_audit.json)
- [Complete test output](../results/reproduction_20261021/unittest.log)

