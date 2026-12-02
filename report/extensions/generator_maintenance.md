# Joint generator and transmission maintenance

Reproduce: `python -m rts_maintenance.ext_generator_maintenance --full-hour-pricing`
(representative-hour runs about 2 min per placement, full-hour runs 6 and 10 min, one core).
Numbers: `results/extensions/generator_maintenance/summary.json`. LaTeX: `generator_maintenance.tex`.

## Setup
- Core case `s42_j10_k2_narrow` (10 branch jobs, weeks 5-17, 2 branch crews per area).
- Six generator overhauls, seed 42 (`numpy.random.default_rng(42)`): per area one ~155 MW steam unit and one
  350-400 MW unit, 2-3 weeks, windows inside weeks 5-16. Random draw: 115_STEAM_3, 118_CC_1, 216_STEAM_1,
  221_CC_1, 316_STEAM_1, 321_CC_1. Co-located variant (same durations and windows): units nearest to each
  area's maintained branches: 121_NUCLEAR_1, 118_CC_1, 223_STEAM_3, 223_STEAM_1, 318_CC_1, 321_CC_1.
- Generator crews: separate pool, 1 per area per week.
- Configuration = (branch set, unit set); unit on maintenance gets zero availability in the DC dispatch
  (`UnitOutageDispatch`, a subclass of `power.Dispatch`). Crew pruning per pool before pricing:
  22,842 subsets -> 9,822 pairs, all feasible; 29,466 LPs, about 66 s on representative hours.

## Results (USD above intact network; Year = all 8,736 hours, 2020 source-local time)

| Plan | Random Rep. | Random Year | Co-located Rep. | Co-located Year |
|---|---:|---:|---:|---:|
| A. Joint (rep-hour optimized) | 24,920 | 309,999 | 3,041,230 | 3,485,059 |
| A. Generators first, copper plate | 24,920 | 309,999 | 3,041,230 | 3,485,059 |
| A. Generators first, intact network | 24,920 | 309,999 | 3,041,230 | 3,485,059 |
| A. Transmission first | 25,003 | 306,723 | 3,041,357 | 3,480,383 |
| B. Joint (full-hour optimized) | 122,813 | 274,880 | 3,172,467 | 3,448,840 |
| B. Generators first, copper plate | 122,813 | 274,880 | 3,251,505 | 3,452,555 |
| B. Generators first, intact network | 122,813 | 274,880 | 3,172,467 | 3,448,840 |
| B. Transmission first | 166,040 | 275,114 | 3,172,548 | 3,452,932 |

Value of coordination (sequential minus joint, in the hours each plan optimizes):
random 0 / 0 / 84 (rep) and 0 / 0 / 234 (full year); co-located 0 / 0 / 127 (rep) and 3,715 / 0 / 4,092 (full year).

## Findings
- Generator calendars barely depend on the network for the random units; coordination is worth under 0.1%.
- Co-located units: full-hour coordination worth 3.7k-4.1k USD, 6.5-7.2% of the 57,071 USD branch increment.
- Representative-hour error (35k USD on the joint calendar) dwarfs the rep-hour coordination value (84-127 USD).
- Lazy exact full-hour pricing (bounds from unit monotonicity and the copper plate, reuse when the removed
  units were idle) proves the full-hour optimum with 7.5% / 12.0% of the 1,650,096 exhaustive LPs.

## Verification
- Branch-only stage reproduces the core optima: -147,705.58 USD (rep hours) and 57,071 USD (full hour).
- Every calendar replayed with freshly built LPs on 156 and 8,736 hours; priced objective equals replay within
  0.05 USD; no flow or unit-limit violation; windows, both crew pools and conflicts checked.

## Limits
One seed, one transmission instance, two unit placements. No unit commitment, ramping or minimum output.
