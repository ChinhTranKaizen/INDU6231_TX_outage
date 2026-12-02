# Extension: overruns and a one-week buffer (`stochastic`)

Run: `python -m rts_maintenance.ext_stochastic robust_full` (about 5 min, full-hour configuration MILP with and without buffer), then `python -m rts_maintenance.ext_stochastic all` (about 90 s plus 35k LPs on a cold cache). Output: `results/extensions/stochastic/summary.json`. LaTeX: `report/extensions/stochastic.tex`.

Assumption: each job overruns +1 week with p=0.20 and +2 weeks with p=0.05, independently; start weeks fixed; 500 scenarios, seed 20261201, same draws for every calendar. Each realized (week, job set) is priced on all 168 hours of its week (210 distinct cells, 35,280 LPs).

| Calendar | Nominal USD | Mean USD | P95 USD | P(infeas) | P(crew) | P(miss) |
|---|---|---|---|---|---|---|
| Network MILP, rep. hours | 89,712 | 103,754 | 176,486 | 0 | 0.254 | 0.782 |
| Separable MILP, rep. hours | 97,474 | 114,261 | 186,697 | 0 | 0.002 | 0.618 |
| Network MILP, full hours | 57,071 | 69,560 | 142,694 | 0 | 0.012 | 0.706 |
| EDD | 180,650 | 227,683 | 336,020 | 0 | 0 | 0 |
| Separable greedy | 97,946 | 114,166 | 187,039 | 0 | 0.002 | 0.594 |
| Network greedy | 125,331 | 141,525 | 214,431 | 0 | 0.078 | 0.582 |
| Crew buffer, rep. hours | 101,249 | 121,342 | 192,771 | 0 | 0.060 | 0.724 |
| Window buffer, rep. hours | 120,620 | 135,513 | 191,022 | 0 | 0.002 | 0.224 |
| Crew buffer, full hours | 57,071 | 69,560 | 142,694 | 0 | 0.012 | 0.706 |
| Window buffer, full hours | 88,981 | 99,738 | 157,541 | 0 | 0.012 | 0.164 |

Crew buffer = crews reserved one extra week and no parallel-circuit start in that week. Window buffer = crew buffer plus the buffer week must fit before the deadline.
