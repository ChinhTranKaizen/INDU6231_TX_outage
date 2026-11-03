# Daily geometric maintenance feasibility study

This replaces the original guaranteed-schedulable synthetic workloads for the proposed random feasibility experiment. The legacy weekly examples remain available as benchmarks. The revised generator is implemented, with one example input and the parameter grid committed. The 66,000-workload full-hour sweep and plots are now complete: every workload is infeasible by a validated universal network-capacity certificate. This classifies the full formulation without constructing or solving full daily scheduling MILPs. See [the completed sweep results and method](feasibility_sweep_results.md). The remaining baseline obstruction must still be addressed before studying nontrivial sensitivity.

## Agreed factors

| Factor | Values or rule |
|---|---|
| Number of mandatory jobs n | Every integer from 1 to 20 |
| Population mean duration mu | 1, 3, 6, 9, 12, 15, 18, 21, 24, 27, 30 days |
| Duration distribution | IID positive-integer geometric, p=1/mu |
| Seasonal probability x | 15%, 30%, 45% per job |
| Seasonal release/deadline window | Exactly 90 calendar days, inclusive |
| Other jobs' window | The full planning horizon |
| Maintained branches | Uniform sample without replacement from all 120 AC branch records |
| Contingency exceptions | B11, C11, B12-1 and B13-2, only as additional unplanned failures (B11 and C11 in the completed sweep) |

There are **20 x 11 x 3 = 660 parameter cells**. No independent variance or standard-deviation factor remains: geometric standard deviation is sqrt(mu*(mu-1)) days. When mu=1, every duration is exactly one day. A mean of 30 days is not a maximum duration of 30 days.

The geometric distribution gives a constant per-day completion probability while a job remains unfinished. This is an assumed duration model rather than an empirical conclusion about maintenance. Each duration is sampled before solving and supplied as known data to the scheduling MILP. The experiment estimates feasibility across random workloads; it does not provide guarantees for durations that remain unknown when a calendar is selected.

## Calendar and fixed implementation assumptions

The horizon remains 364 days to match the existing 8,736-hour input profiles, starting at the first source-local timestamp. Days are indexed 1 through 364. A p-day job starting on day s occupies days s through s+p-1, and its deadline is an inclusive completion deadline.

Each job independently receives a seasonal flag with probability x/100. Exact percentages cannot be attained for all n, especially n=1, so the target percentage is an expectation over repeated samples. Both the target and the realized count are saved.

Each seasonal job independently receives a uniformly drawn release day in 1 through 275; its deadline is release+89. Thus its window contains exactly 90 days and stays within the horizon. This is a synthetic rolling window rather than a calibrated weather-based seasonal restriction. A nonseasonal job has release day 1 and deadline day 364. Window placement is independent of duration and branch selection.

The existing two-crews-per-area setting is held fixed. Each job needs one crew, with jurisdiction assigned to its branch's source-side area, including inter-area branches. The generated `crews.csv` records these assumptions by day. No artificial pairwise work conflicts or topology strata are added in this study, since those were features of the earlier hand-designed benchmarks.

Every sampled job is mandatory and nonpreemptive. Durations are never clipped to 90 days, the horizon or the job's window, and impossible workloads are never resampled. If a duration exceeds its own window, `duration_fits_window=0` and the instance lists an intrinsic infeasibility certificate. Such cases belong in the study denominator. Likewise, branch selections are not filtered using network or scheduling feasibility.

All four excepted branches stay in the branch sampling population. If selected for planned maintenance, their removal must still satisfy the network constraints: the contingency exception does not waive planned-outage feasibility. All other additional branch failures remain included, including islanding contingencies newly created by maintenance. See [the security scope note](n_minus_one.md).

## Reproducibility and comparison

Independent NumPy random streams generate branch permutations, duration uniforms, seasonal flags and window starts. A fixed seed constructs a common 20-job parent draw; smaller n uses its prefixes. Inverse geometric CDFs reuse duration uniforms across means, and shared seasonal uniforms create nested flags across x values. Each parameter cell has the requested marginal distributions, while paired samples reduce noise when comparing parameter changes. Independent repetition seeds are still required for estimating probabilities.

`configs/feasibility_study.json` records the study factors and fixed assumptions under the current four-exception policy. `configs/feasibility_study_b11_c11.json` preserves the definition the completed sweep ran with. `data/experiments/grid.csv` lists all 660 cells. The example `data/experiments/example_s42_n10_m9_x30/` contains ten jobs with mean nine-day geometric durations, target seasonal probability 30%, seed 42, and daily crew availability. Its manifest states that network feasibility has not been solved and records the source and file hashes.

```bash
python -m rts_maintenance experiment-grid
python -m rts_maintenance generate-daily --jobs 10 --mean-days 9 \
  --seasonal-percent 30 --seed 42 \
  --output data/experiments/example_s42_n10_m9_x30
```

The daily schema uses `duration_days`, `release_day` and `deadline_day`; it must not be passed to the legacy weekly model or rounded to weeks. A future daily model that requires full MILP solves must also choose and document its electrical check-hour resolution. The completed certificate-based sweep checks a necessary condition over all 8,736 actual hours. The existing three weekly representative hours do not certify every daily topology or every actual operating hour.

## Remaining baseline prerequisite

With only the B11/C11 exceptions, 20 of the 8,736 actual baseline hours fail under B12-1/B13-2 contingencies, and the completed sweep certified every workload infeasible for that reason. On 2026-11-03 the project owner added B12-1 and B13-2 to the exceptions. The baseline now passes in all 8,736 hours, and no supply or load data changed. This removes the universal certificate, so a sweep under the current policy needs a daily network MILP with a documented check-hour resolution. See [the exception reasons and consequences](n_minus_one.md).

## Measurement and completed run

A 30-workload pilot was followed by 100 independent repetitions per cell, now recorded in the configuration. The full sweep sampled 66,000 workloads and found all infeasible by the reusable network certificate. No full network scheduling MILP solves were needed or claimed. Record proven feasible, proven infeasible and unresolved outcomes separately. A time-limited feasible incumbent proves feasibility even if operating-cost optimality is unproven; a timeout without an incumbent does not prove infeasibility.

If all samples are resolved, report feasible count divided by repetitions, with a binomial confidence interval. If some are unresolved, report their count and the feasibility bounds [feasible/R, (feasible+unresolved)/R] rather than silently treating them as infeasible or removing them from the denominator. Separate direct window/crew infeasibility from electrical/security infeasibility when diagnostics support that distinction.

The completed figures show one feasibility heatmap for each seasonal probability, with n and mean duration on the axes, plus a separately labelled window-infeasibility diagnostic. No independent-standard-deviation panels remain. See [the sweep report](feasibility_sweep_results.md).
