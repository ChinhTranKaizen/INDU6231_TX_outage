# Preemption extension

Code: `rts_maintenance/ext_preemption.py` (`python -m rts_maintenance.ext_preemption`, then `--full-hour-core`, then `--full-hour --instances s42_j10_k1_narrow s43_j10_k1_narrow s44_j10_k1_narrow`, then `--summarize`).
Results: `results/extensions/preemption/` (`summary.json`, per-instance JSON, one calendar CSV per run).
Report text: `report/extensions/preemption.tex`.

Model: weekly set variables z_tS with (C1)-(C2) are unchanged. Binary activity y_jt, block-start u_jt and split flag w_j replace (S1)-(S2):

- (R1) sum_t y_jt = p_j + eps * w_j
- (R2) y_jt - y_j,t-1 <= u_jt <= min(y_jt, 1 - y_j,t-1)
- (R3) sum_t u_jt = 1 + w_j, w_j = 0 if p_j = 1
- objective: sum [Q_t(S) - Q_t(empty)] z_tS + sigma * sum_j w_j

eps = 1 adds one extra crew-week (branch out) per split. A 1 USD tie-breaker per split is in the solve and excluded from reported costs.

Checks: the one-block restriction equals `ConfigurationModel.solve()` within 0.05 USD; the split replay equals `evaluate(full_hours=True)` on the non-preemptive calendar within 0.05 USD; every split calendar passes an independent audit of windows, durations, block counts, crews and conflicts; all weeks are replayed on all 8,736 hours.
