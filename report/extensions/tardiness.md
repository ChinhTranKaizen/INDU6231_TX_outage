# Soft deadlines: network cost against tardiness

Model: each deadline d_j becomes d_j + 4 weeks. Tardiness T_j = max(0, s + p_j - 1 - d_j). Objective: sum_t [Q_t(S) - Q_t(empty)] z_tS + lambda * sum_j w_j T_j (USD, lambda in USD per weighted job-week). Code: `rts_maintenance/ext_tardiness.py` (representative-hour pricing: `python -m rts_maintenance.ext_tardiness`; all-hour pricing: add `--full`, about 18 min per instance). Figure and tables: `python -m rts_maintenance.ext_tardiness_report`.

Full-year cost above the intact network, USD, w_j = 1, L = 4 (all 8,736 hours, source-local time):

| Instance | Pricing | Hard deadlines | lambda = 0 | Saving | Tardiness at lambda = 0 |
|---|---|---|---|---|---|
| s42 (core) | all hours | 57,071 | 32,549 | 24,522 (43.0%) | 19 job-weeks, 5 late jobs |
| s43 | all hours | 105,545 | 40,399 | 65,146 (61.7%) | 17 job-weeks, 7 late jobs |
| s42 (core) | 3 rep. hours/week | 89,712 | 112,098 | -22,386 | 12 job-weeks, 4 late jobs |
| s43 | 3 rep. hours/week | 201,412 | 178,755 | 22,657 | 12 job-weeks, 5 late jobs |

Representative-hour pricing misranks calendars by more than 20,000 USD, so the all-hour sweep carries the conclusions. Lateness-free calendars appear at lambda of 3,000 to 5,000 (s42) and 100,000 (s43) USD per job-week under all-hour pricing and w_j = 1. Full table: `results/extensions/tardiness/table.json`; subsection text: `report/extensions/tardiness.tex`.
