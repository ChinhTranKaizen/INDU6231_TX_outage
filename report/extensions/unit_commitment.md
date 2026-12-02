# Extension: unit commitment in the weekly configuration cost

Code: `rts_maintenance/ext_unit_commitment.py` (`python -m rts_maintenance.ext_unit_commitment --weeks 9 10`, about 21 min on one core).
Results: `results/extensions/unit_commitment/` (`summary.json`, `configuration_costs.csv`, `topology_solves.csv`). LaTeX: `report/extensions/unit_commitment.tex`.

## Model
168-hour DC unit commitment for the 73 thermal units: PMin, binary commitment, tight minimum up/down inequalities, ramp limits (only binding for CC and 350 MW coal), warm-start cost (cold for nuclear). Energy keeps the hourly LP's linear full-load cost; renewables curtailable; zero shedding; outage set removed; free commitment at hour 0. With PMin = 0 and no commitment rules it equals the sum of the 168 hourly LPs within $1e-8.

The MILP stops at 240 s with a 1.4-1.5% gap (about $95k/week), larger than any configuration increment. We price each set two ways:
- **UC-LP**: LP relaxation (full re-commitment, u in [0,1]), 3-6 s.
- **UC-held**: steam/CC/nuclear commitment fixed at the intact MILP incumbent, CTs re-commit with u in [0,1], <1 s.

Scope: weeks 9 and 10 of `s42_j10_k2_narrow` (112 configurations each; 45 and 80 distinct topologies). Week 11 did not fit.

## Results (USD, all 168 hours per week)
| | W9 LP | W9 UC-LP | W9 UC-held | W10 LP | W10 UC-LP | W10 UC-held |
|---|---|---|---|---|---|---|
| Intact cost | 5,530,670 | 6,442,206 | 6,537,423 | 5,465,649 | 6,392,163 | 6,488,384 |
| Mean increment | 28,658 | 303 | 7,213 | 59 | 545 | 685 |
| Max increment | 142,265 | 6,924 | 56,127 | 6,152 | 7,715 | 7,439 |
| Spearman vs LP | 1 | 0.09 | 0.71 | 1 | -0.96 | -0.97 |
| Rank of LP-calendar set (of 112) | 3 | 104 | 76 | 41 | 67 | 67 |

- Intact UC MILP incumbent: 6,537,516 (bound 6,443,619) week 9; 6,492,827 (bound 6,395,049) week 10. UC adds 16.5-18.8% to the weekly cost.
- Outage increments shrink: C31-1 + C31-2 in week 9 is $73,700 (LP), $2,231 (UC-LP), $11,817 (UC-held).
- Best configuration per week changes in both weeks under both UC pricings.
- Calendar test (UC increments in weeks 9-10, full-hour LP prices elsewhere): UC-LP moves 7 of 10 jobs, UC-held moves 5. In weeks 9-10 the new calendars save $12,304 and $8,560 of UC cost over the LP calendar. Their full-year LP replay costs $98,354 and $67,448 against the LP optimum of $57,071.

## Caveats
UC-LP and UC-held are approximations whose error against the exact UC exceeds the increments; the hybrid calendar test mixes two cost models.
