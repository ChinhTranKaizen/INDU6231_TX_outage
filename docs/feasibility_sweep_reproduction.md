# Feasibility sweep reproduction — 2026-10-21

The current default branch was commit `a36bfd2933c99f4d5b6cdc308514bd63a87316a5`. Its source files were obtained through the authenticated GitHub connection, without relying on earlier chat files. All eight requested entry-point files were read before running the study. The original model, source lock, configuration, generator and sweep implementation were used unchanged.

## Reproduced outcomes

| Measure | Result |
|---|---:|
| Parameter cells | 660 |
| Repetitions per cell | 100 |
| Sampled workloads | 66,000 |
| Sampled job records | 693,000 |
| Proven feasible | 0 |
| Proven infeasible | 66,000 |
| Unresolved | 0 |
| Full network scheduling MILP solves in the sweep | 0 |
| Aggregate supply LP solves in the sweep | 1 |
| Preventive dispatch LP iterations in the sweep | 2 |
| Workloads containing a duration/window violation | 2,106 |
| Maximum sampled duration | 265 days |

Every cell has 0 feasible, 100 infeasible and 0 unresolved workloads, giving a 0% network-feasibility rate. The full [cell table](../results/feasibility_sweep/cells.csv), including all 660 workload-stream hashes and repetition-ordered window masks, is byte-identical to the published table. Its SHA-256 is `c20c6f0248ad87a69444e80c0f04cc16813f4db76256e5106817a947e51a2574`.

The [capacity-cut certificate](../results/feasibility_sweep/security_certificate.json) is also byte-identical. The reproduced run summary differs only in elapsed time: 16.656 seconds for certificate validation and sampling, excluding plotting, versus 8.090 seconds in the published run. This is certificate-classification runtime, not daily MILP performance. The new [run summary](../results/reproduction_2026_10_21/sweep_summary.json) preserves the reproduced timing without overwriting the original summary.

Seeds 10000–10099, the common 20-job parent rosters, nested prefixes, duration uniforms, seasonal uniforms and independent window stream were preserved. No draws were discarded, clipped or resampled. The existing code retains B11/C11 in maintenance sampling and operating constraints, excluding them only as additional contingencies. No electrical, crew or calendar assumptions changed.

## Independent baseline replay and obstruction

The reproduction additionally reran both baseline security audits with zero shedding and only the B11/C11 exceptions:

| Baseline audit | Hours checked | Feasible | Infeasible |
|---|---:|---:|---:|
| Weekly representative hours | 156 | 156 | 0 |
| Every actual modeled hour | 8,736 | 8,716 | 20 |

The full-hour replay used 8,754 preventive dispatch LP iterations and took 106.702 seconds. It successfully audited 1,028,488 feasible hour/contingency pairs; maximum overload on feasible hours was below `8e-13 MW`. The 20 failed hour indices exactly match both the published full-hour audit and the cut certificate. These audit LP iterations are separate from the sweep's LP counts and are not scheduling MILP solves.

At zero-based hour 4839 (source-local 2020-07-20 15:00, day 202), buses 207–208 require 296 MW. Available local generation is 110 MW. B12-1 and B13-2 are the two cut-boundary branches, rated 175 MW each; no HVDC link crosses this cut. Failure of either branch therefore leaves at most 175 MW of imports:

`296 − 110 − 175 = 11 MW` of unavoidable shortage.

The certificate checks all four boundary-maintenance patterns:

| Maintained boundary branches | Maximum imports in the limiting included state |
|---|---:|
| Neither | 175 MW |
| B12-1 only | 0 MW |
| B13-2 only | 0 MW |
| Both | 0 MW |

An included state means the planned base state or a permitted additional in-service boundary failure. Consequently, even the best possible maintenance pattern cannot guarantee more than 175 MW of imports. Removing internal branches cannot increase the optimistic local-generation or boundary-rating bounds. The cut therefore rules out every possible maintenance calendar, rather than merely checking an intact baseline and assuming all branch removals are harmful. An aggregate supply LP and the preventive DC dispatch LP independently confirm infeasibility at the witness hour.

## Heatmaps and separate window diagnostics

![Full-hour network feasibility](../results/feasibility_sweep/feasibility_heatmaps.png)

Both regenerated PNGs and the network-feasibility SVG match the published Git blob hashes exactly. The committed window-diagnostic SVG was truncated at 73,691 bytes, ending inside a `<use>` element at line 2459. Its original Git blob SHA was independently verified as `2bfc0dc811b5e32c08bf03bfe2cde4bb11609321`. The reproduced complete SVG is 255,240 bytes, parses successfully as XML and replaces that corrupt artifact. Both regenerated SVG files pass XML parsing. The diagnostic PNG itself was already complete and reproduces exactly.

![Duration/window infeasibility only](../results/feasibility_sweep/window_infeasibility_heatmaps.png)

The 2,106 window-infeasible workloads overlap the 66,000 network-certified failures; they are not additional cases. Passing the duration/window check does not establish crew or network feasibility. The sweep does not separately solve crew-only feasibility.

For the illustrative `n=20, μ=30` cells:

| Seasonal probability | Sampled duration/window failure rate | Theoretical rate | Full network feasibility |
|---|---:|---:|---:|
| 15% | 12% | 13.28% | 0% |
| 30% | 23% | 24.87% | 0% |
| 45% | 39% | 34.97% | 0% |

The two-sided 95% binomial interval for zero successes in 100 samples has an upper endpoint of about 3.62%. Separately, the universal certificate proves the model's population network-feasibility rate is exactly zero; that conclusion does not rely on sampling confidence.

## Reproduction and validation

Environment: Python 3.12.14, NumPy 2.3.5, SciPy 1.17.0 and Matplotlib 3.10.8. Fetch verified all 14 upstream files at RTS-GMLC revision `3ece0d3725c844056132393ee252b3083dd4eab4`. Preparation regenerated 73 buses, 120 AC branch records including transformers, 158 generator records, one assumed ±100 MW controllable HVDC link, and all 8,736 modeled hours. The processed-manifest SHA-256 matches the published run: `2ae72c91cd94cb763d4cc830fa1455fa3119aba7d6a04ad13c090cb7735a8839`.

Executed from the repository root:

```bash
python -m pip install -r requirements-plots.txt
python -m rts_maintenance fetch
python -m rts_maintenance prepare
python -m rts_maintenance sweep --repetitions 100 --plots

# Regenerate prerequisites for the existing integration tests.
python -m rts_maintenance suite
python -m rts_maintenance screen
python -m rts_maintenance export-opl
python -m unittest discover -s tests -v

# Additional independent baseline verification.
python -m rts_maintenance audit-security \
  --output results/reproduction_2026_10_21/baseline_representative_audit.json
python -m rts_maintenance audit-security --full-hours \
  --output results/reproduction_2026_10_21/baseline_full_hour_audit.json
```

All **35 tests passed with no skips**, including independent DC contingency replay, islanding behavior, exception scope, the cut certificate, random-generation contracts and legacy weekly MILP checks. The weekly test solves do not constitute daily scheduling validation. The [test log](../results/reproduction_2026_10_21/tests.log), [machine-readable comparisons](../results/reproduction_2026_10_21/verification.json), [representative audit](../results/reproduction_2026_10_21/baseline_representative_audit.json) and [full-hour audit](../results/reproduction_2026_10_21/baseline_full_hour_audit.json) preserve the evidence.

## Prerequisite for useful scheduling sensitivity

Under the unchanged assumptions, altering job count, duration, seasonal probability or maintenance dates cannot remove this system-wide annual obstruction. More repetitions cannot reveal nonzero network-feasibility rates. The window diagnostic can still vary across workloads.

A future experiment needs an explicitly agreed change that removes the baseline supply cut, followed by a complete baseline security audit. For example, sufficient available local supply or additional secure import capacity could address this necessary condition. The witness needs at least 11 MW more local supply or secure imports; that is a necessary correction at this cut, not a guarantee of full-network annual feasibility. Corrective redispatch alone cannot overcome this physical capacity deficit. Changing loads, ratings or the contingency scope would define a different documented experiment and was not done here.

After any approved baseline repair, a general daily network scheduling formulation (or another rigorous exact classification method) is still required. The existing weekly optimizers must not receive rounded daily jobs, and the 156 representative hours cannot stand in for full-hour validation. The present runner correctly refuses classification when its universal certificate is unavailable.
