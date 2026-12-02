# Column generation for the configuration model

Code: `rts_maintenance/ext_column_generation.py` (`python -m rts_maintenance.ext_column_generation` reruns all five cases;
`--case s42_j10_k2_wide:full` runs one). Results: `results/extensions/column_generation/summary.json`, one
`*_history.csv` (per-iteration master value, Lagrangian bound, counters) and one `*_calendar.csv` per case.

## Method

- **Restricted master**: LP relaxation of the configuration model, (S1) and (C1)-(C2) over a pool of sets per week.
  The pool starts with the empty set, all singletons and the weekly sets of the EDD calendar. Artificial coverage
  variables (1e8 USD per unit) keep it feasible. (S3)-(S4) are implied by (C2) and omitted.
- **Reduced cost**: `rc_t(S) = Q_t(S) - Q_t(empty) - mu_t - sum_{j in S} lam_jt`, with HiGHS marginals
  (`rc = c - A^T y`), sign-checked after every master solve.
- **Exact pricing**: one MILP per week, the direct big-M model restricted to that week, with binary `u_j` per
  eligible job, (N1)-(N7) per hour, (S3)-(S4) on `u`, objective `sum_h w_h c'G_h - sum_j lam_jt u_j`. Its
  optimum equals `min_S rc_t(S)`; its dual bound gives a valid Lagrangian bound `z_RMP + sum_t min(0, beta_t)`.
  Each returned set is re-priced with the LP oracle (max MILP-vs-LP mismatch 1e-4 USD).
- **Price-and-branch**: integer master over generated columns. If it is above the bound, every set with
  `rc < UB - LB` is added (no-good loop on the pricing MILP) and the integer master is re-solved: a proven optimum.
- **Full-hour runs**: the 168-hour pricing MILP takes about 70 s per week, so a 3-representative-hour proxy MILP
  proposes sets (re-priced on all hours), and the exact full-hour MILP runs only when the proxy finds nothing.
- **Negative result kept as an option (`:bnb`)**: branch and bound over subsets bounded by a dispatch LP with the
  DC flow law dropped on undecided branches. Valid but weak (week-7 root bound -339,310 USD against single
  outages near -4,316 USD), so it priced 559 of 586 sets and ran 4,686 extra LPs.

## Results (USD above the intact network; every number is in `summary.json`)

| Case | Pricing | Sets (all / priced) | LPs (enum / CG) | Time (s) | LP bound | Price-and-branch | Enumerated optimum |
|---|---|---|---|---|---|---|---|
| Core, rep. hours | MILP | 586 / 150 | 1,758 / 450 | 13 | -147,705.58 | -147,705.58 | -147,705.58 |
| Core, rep. hours | LP B&B | 586 / 559 | 1,758 / 6,363 | 14 | -147,705.58 | -147,705.58 | -147,705.58 |
| Wide, rep. hours | MILP | 8,936 / 1,233 | 26,808 / 3,699 | 526 | -268,992.70 | -268,975.97 | -268,975.97 |
| Core, all hours | MILP | 586 / 314 | 98,448 / 52,752 | 1,090 | 57,070.79 | 57,070.79 | 57,070.79 |
| Wide, all hours | MILP (truncated) | 8,936 / 446 | 1,501,248 / 74,928 | 1,323 | -736,453 | -26,990.05 | not run |

- Every optimum matches enumeration to the cent; every calendar was replayed with `evaluate` (zero shedding).
- Wide rep.: integer master over 548 CG columns already optimal; completion (670 sets, 312 s) proves it.
- Wide full-hour: one exact round (15 of 25 pricing MILPs hit the 60 s limit), so no certificate. The calendar
  costs -26,990 USD over 8,736 hours vs 76,376 USD for the representative-hour optimum (results/sensitivity).
- CG uses far fewer LPs but more wall time than enumeration here: pricing MILPs (big-M) dominate.
- Caveats: the core full-hour row ran before the proxy loop cap (6 proxy MILPs per week and round) was added;
  the wide-rep completion used the best Lagrangian bound, which equalled the final round's bound
  (the committed code now uses the final round's bound, which is the correct threshold).
