# Local search on the configuration table (extension `local_search`)

Code: `rts_maintenance/ext_local_search.py` (`python -m rts_maintenance.ext_local_search rep|full|grid|summary`).
Results: `results/extensions/local_search/` (`summary.json` holds every number below). LaTeX: `report/extensions/local_search.tex`.

A calendar costs the sum over weeks of one table lookup Q_t(A_t) - Q_t(empty); a move is feasible only if every touched week is in the table.
Neighborhoods: shift (one job), swap (two starts exchanged), joint (two jobs to any new starts).
Methods: first-improvement descent; simulated annealing (seed 42, 3M iterations, 10 s cap) followed by one descent (SA+LS).
Starts: EDD, separable greedy, network greedy.

Table objectives in kUSD above the intact network (representative-hour tables are offset by the baseline mismatch; only differences are meaningful). Gaps in USD to the MILP table optimum. "Year" is the replay of the calendar on all 8,736 hours.

| Instance | Start rule | Before | After | Gap before | Gap after | Moves | Desc. s | SA+LS gap | SA+LS s | Year before | Year after |
|---|---|---|---|---|---|---|---|---|---|---|---|
| core10 | EDD | 216.6 | -147.7 | 364,284 | 0 | 22 | 0.004 | 0 | 7.6 | 180.7 | 89.7 |
| core10 | separable greedy | -139.1 | -147.7 | 8,610 | 0 | 7 | 0.004 | 0 | 7.0 | 97.9 | 89.7 |
| core10 | network greedy | -131.3 | -147.7 | 16,438 | 0 | 6 | 0.004 | 0 | 7.5 | 125.3 | 89.7 |
| core20 | EDD | 174.2 | -206.5 | 380,672 | 0 | 45 | 0.018 | 0 | 8.1 | 128.8 | 24.6 |
| core20 | separable greedy | -196.3 | -206.5 | 10,208 | 0 | 24 | 0.019 | 0 | 7.2 | 34.2 | 24.6 |
| core20 | network greedy | -188.5 | -206.5 | 18,035 | 0 | 16 | 0.018 | 0 | 7.3 | 61.3 | 24.6 |
| core30 | EDD | 397.3 | -189.2 | 586,472 | 0 | 50 | 0.054 | 0 | 7.4 | 381.6 | 255.3 |
| core30 | separable greedy | -175.2 | -189.2 | 13,947 | 0 | 20 | 0.061 | 0 | 8.4 | 267.3 | 257.0 |
| core30 | network greedy | -171.2 | -189.2 | 17,915 | 0 | 12 | 0.042 | 0 | 7.3 | 294.3 | 257.3 |
| core10 full-hour | EDD | 180.7 | 57.1 | 123,580 | 0 | 14 | 0.002 | 0 | 7.3 | 180.7 | 57.1 |
| core10 full-hour | separable greedy | 97.9 | 57.1 | 40,875 | 0 | 11 | 0.002 | 0 | 7.0 | 97.9 | 57.1 |
| core10 full-hour | network greedy | 59.1 | 57.1 | 1,990 | 0 | 1 | 0.002 | 0 | 7.1 | 59.1 | 57.1 |

MILP calendar full-year costs: core10 89.7, core20 24.6, core30 250.3 kUSD; core10 full-hour optimum 57,070.79 USD (re-priced from an empty LP cache: 57,070.79 USD).
Table build seconds: 4.3, 23.1, 49.5 (representative), 223.6 (full-hour, 98,448 LPs).

## Findings

- Descent reaches the table optimum from all 12 starts; annealing alone also does. Descent from 20 random calendars per table reaches it 80 of 80 times.
- Pair moves matter: shift-only descent stalls 3.2 to 8.7 kUSD above the optimum on the three representative-hour cores (random starts reach the optimum 1, 0, 0 of 20 times). Shift plus swap stalls 3.2 to 7.1 kUSD on core 20 and 30.
- On the other eleven 10-job instances (table objective only) descent reaches the optimum from 26 of the 28 rule calendars; it stops 2,257 USD above on `s43_j10_k2_wide` from EDD and separable greedy. Random-start descent reaches the optimum in 207 of 220 runs (worst gap 3,470 USD). The greedy rules fail to build a calendar on `s42_j10_k1_narrow` (separable), `s43_j10_k1_narrow` and `s44_j10_k1_narrow` (both), so no local search start exists there.
- Network greedy: table gap 16.4/18.0/17.9 kUSD, full-year excess over the MILP calendar 35.6/36.8/44.0 kUSD on core 10/20/30. Local search closes the table gap in 6/16/12 moves (each with one joint move). On the full-hour table the gap is 1,990 USD (3.5%) and one shift closes it.
- Core 30 caveat: descent calendars tie the MILP on the table (gap < 1e-6 USD) but cost 255.3/257.0/257.3 kUSD over the year vs 250.3 kUSD for the MILP calendar (SA+LS: 255.1). The representative-hour table cannot rank tied calendars.
- The search costs milliseconds; the table dominates the cost. Descent reads 228-291 of 586 (core10), 628-882 of 3,126 (core20) and 890-1,203 of 5,809 (core30) table entries. A lazy oracle was not implemented.
