# Project summary

**Question.** Does pricing each transmission outage on its own give a different maintenance calendar from a model that prices simultaneous outages in a DC dispatch? And how often can a random maintenance workload fit into a year under preventive N-1?

**Setup.** RTS-GMLC 73-bus system: 120 AC branches, 158 generators and 8,736 hours of 2020. The cost studies use synthetic weekly instances with mandatory jobs, two crews per area and narrow windows. Most optimizers price 3 representative hours per week (156 hours), and every calendar then gets a replay on all 8,736 hours. The full-hour runs price every set on all 168 hours of its week instead. All dollar figures are simulated generation cost above the intact network, under the simplifications in [data.md](data.md). [formulation.md](formulation.md) states every model.

## Main findings

1. **Network coupling saves little and the saving does not generalize.** Across the 12 ten-job instances of the sensitivity grid, the mean full-year saving of the network-aware calendar is $3.1k and the median $60. The core family looks better: $7,762 (8.0%) less than the separable calendar for 10 jobs, $23,518 less for 20 and $34,151 less for 30, but these are nested prefixes of one seed. Every calendar serves all load.
2. **The configuration MILP solves the joint problem fast.** For 10 jobs it matches the direct big-M optimum to the cent in 0.01 s plus 7 s of LP pricing, against 109 s for the direct model. Pricing, not the MILP, sets the run time: 74 s of pricing against 0.1 s of solving at 30 jobs.
3. **Representative hours misprice calendars and can mislead the choice.** They predict negative increments of $140k to $207k where the full-hour replay finds positive ones, and they overstate the intact baseline by $19.6M (4.5%). Across the 12-instance grid, the calendar they make network-aware beats the separable one over the full year in only 6 instances, and a one-pass rule beats it in 5. Pricing all 8,736 hours inside the optimizer is worth $4.9k to $95.9k per narrow 10-job instance, while the coupling saving priced the same way is $0 to $7.8k.
4. **Preventive N-1 needs four exceptions.** Strict N-1 fails 172 baseline hours before any maintenance. With B11, C11, B12-1 and B13-2 excepted, the 10-job secure calendar passes all 8,736 hours, and preventive dispatch adds $30.0M to its full-year cost.
5. **Topology decides daily feasibility.** Under the four exceptions, 18.9% of 66,000 random daily workloads admit a full-hour secure calendar, from 81% with one job to 1% with twenty. Twenty-six branches can never come out for a day under zero-shedding N-1 (22 fail in every hour, four in some hour of every day), no feasible workload contains one, and the feasible rate tracks the chance of drawing none of them.

## Optimization results

### MILP solves

Objective: representative-hour increment above the intact network, in USD, weighted by hours. Solver: HiGHS through `scipy.optimize.milp`, 1e-6 relative gap. Every run below reached its optimum or proved infeasibility inside its 120 s limit. The direct big-M model used 109 s of it.

| Run | Model | Status | Objective (USD) | Dual bound (USD) | Gap | B&B nodes | Binaries | Continuous vars | Rows | Pricing | MILP time |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| 10 jobs | Separable | Optimal | -84,369.85 | -84,369.85 | 0 | 1 | 46 | 130 | 179 | screening | 0.006 s |
| 10 jobs | Direct big-M | Optimal | -147,705.58 | -147,705.58 | 0 | 5,196 | 46 | 16,706 | 8,915 | matrix build | 109.21 s |
| 10 jobs | Configuration | Optimal | -147,705.58 | -147,705.58 | 0 | 1 | 46 | 716 | 322 | 7.01 s, 586 sets, 1,758 LPs | 0.010 s |
| 20 jobs | Separable | Optimal | -132,263.59 | -132,263.59 | 0 | 1 | 99 | 380 | 495 | screening | 0.006 s |
| 20 jobs | Configuration | Optimal | -206,513.04 | -206,513.04 | 0 | 1 | 99 | 3,506 | 894 | 38.62 s, 3,126 sets, 9,378 LPs | 0.054 s |
| 30 jobs | Separable | Optimal | -110,050.30 | -110,050.30 | 0 | 1 | 147 | 750 | 930 | screening | 0.007 s |
| 30 jobs | Configuration | Optimal | -189,161.71 | -189,161.71 | 0 | 1 | 147 | 6,559 | 1,705 | 73.94 s, 5,809 sets, 17,427 LPs | 0.105 s |
| 10/20/30 jobs | N-1, strict | Infeasible | none | none | none | 0 | 46/99/147 | | | 1.2-1.3 s | < 0.003 s |
| 10 jobs | N-1, B11/C11 excepted | Optimal | 26,447,610.64 | 26,447,610.64 | 0 | 1 | 46 | 591 | 322 | 19.36 s, 460 sets (126 excluded), 2,587 LPs | 0.009 s |
| 10 jobs | N-1, four exceptions | Optimal | 25,334,106.60 | 25,334,106.60 | 0 | 1 | 46 | 591 | 322 | 9.28 s, 460 sets (126 excluded), 2,575 LPs | 0.006 s |

- The direct and configuration models reach the same optimum and the same calendar. The configuration model closes at the root node. The big-M model needs 5,196 nodes.
- The separable objective sums single-outage costs, so it differs from that calendar's joint cost. On representative hours its 10-job calendar costs $-140,618$ jointly, against the $-84,370$ it predicts. The 20- and 30-job gaps are similar ($-178,907$ vs $-132,264$; $-161,275$ vs $-110,050$). Outage interactions are worth about $46k to $56k per calendar.
- The N-1 objectives include a constant for weeks outside every job window: $18,757,921.80 under B11/C11 and $17,644,417.75 under four exceptions. Strict N-1 fails in those fixed weeks (29, 30 and 33), so the code declares the model infeasible before it enumerates any configuration.
- Solution quality: row violations at most 2.9e-11, binary fractionality at most 1.1e-15, and independent fixed-outage LPs reproduce every objective within $0.02.

### Calendars on representative and actual hours

Incremental cost above the intact network. Intact baseline: $452,382,544.47 on representative hours and $432,762,743.42 on all 8,736 hours.

| Case | Calendar | Representative hours | All 8,736 hours |
|---|---|---:|---:|
| 10 jobs | Separable | -140,618.03 | 97,473.50 |
| 10 jobs | Network-coupled | -147,705.58 | 89,711.74 |
| 10 jobs | **Saving** | **7,087.55** | **7,761.76 (7.96%)** |
| 20 jobs | Separable | -178,907.15 | 48,094.34 |
| 20 jobs | Network-coupled | -206,513.04 | 24,576.66 |
| 20 jobs | **Saving** | **27,605.89** | **23,517.68** |
| 30 jobs | Separable | -161,275.28 | 284,487.76 |
| 30 jobs | Network-coupled | -189,161.71 | 250,336.82 |
| 30 jobs | **Saving** | **27,886.43** | **34,150.94** |
| 10 jobs, N-1 B11/C11 | Secure | 26,447,610.64 | infeasible in 20 hours |
| 10 jobs, N-1 four exceptions | Secure | 25,334,106.60 | 29,974,989.12 |

- No calendar sheds load, and no AC, HVDC or open-branch flow exceeds its limit. The 20- and 30-job calendars peak at 100% AC loading (C6).
- The four-exception secure calendar passes 1,009,848 hour-contingency checks, with a maximum post-contingency overload of 4.0e-12 MW and a peak base-case loading of 86.7% (C29).
- Under B11/C11, the secure calendar is optimal on representative hours but fails 20 summer hours in the 207/208 pocket, which fall outside its maintenance weeks.

### Daily feasibility sweep (66,000 workloads)

| Policy | Feasible | Infeasible | Unresolved | Method | Run time |
|---|---:|---:|---:|---|---|
| B11, C11 excepted | 0 | 66,000 | 0 | One capacity-cut certificate at buses 207/208, no MILP | seconds |
| B11, C11, B12-1, B13-2 excepted | 12,496 (18.9%) | 53,463 | 41 | Daily Benders: 13,435 master MILPs, 647,140 secure LPs | 70 min on 13 cores, plus a 2.6 h retry |

Under four exceptions, capacity cuts settle 51,270 workloads without an MILP, and 2,106 fail because a job runs longer than its window. Another 87 have calendars that fit crews and windows, but network cuts exclude all of them. 200 sampled witness calendars pass a fresh replay on all 8,736 hours. [feasibility_sweep.md](feasibility_sweep.md) has the heatmaps and the breakdown by job count.

## Caveats

- **Zero-shedding N-1 is strict on radial load.** It rules out 26 branches, and that one rule drives the sweep.
- **Some verdicts hinge on sub-MW margins.** C2, C6 and C7 fail in a single hour (5414) by 0.183 MW, and C26 fails a thermal limit in that same hour.
- **Most optimizers prove optimality on representative hours only.** Full-hour replays prove feasibility and realized cost. Full-hour pricing certifies full-year optima for seven 10-job instances; the 20- and 30-job results rest on representative hours.
- **The weekly and daily studies use different time steps**, so their results do not transfer one to one.

[formulation.md](formulation.md) lists all seven caveats.

## Where to look

The final report ([report/final_report.pdf](../report/final_report.pdf)) has the full-hour results, the heuristics, local search and the eleven extensions. This file and the ones below keep the numbers behind the core runs.

| Topic | File |
|---|---|
| Data, assumptions, instance generator | [data.md](data.md) |
| Models and constraints | [formulation.md](formulation.md) |
| Planned-topology cost studies | [planned_topology.md](planned_topology.md) |
| N-1 policy, exceptions, secure calendar | [n_minus_one.md](n_minus_one.md) |
| Daily feasibility sweep | [feasibility_sweep.md](feasibility_sweep.md) |
