# Full-hour feasibility sweep results

> These results apply to the B11/C11 exception policy. On 2026-11-03 the project owner also excepted B12-1 and B13-2; the capacity-cut certificate below does not hold under that policy. See [the current exception policy](n_minus_one.md#current-policy-four-contingency-exceptions-approved-2026-11-03).

An independent [21 October 2026 reproduction](feasibility_sweep_reproduction_20261021.md) matched all 660 cell results, the certificate and both PNG heatmaps exactly, passed all 35 tests, and re-audited all 8,736 baseline hours. It also repaired a truncated diagnostic SVG.

The sweep sampled **100 workloads for each of 660 parameter cells: 66,000 workloads and 693,000 job records**. Every workload is proven infeasible under the agreed annual, zero-shedding N-1 constraints with only B11/C11 excluded. There are no unresolved classifications.

| Setting | Run value |
|---|---|
| Job counts | 1 through 20 |
| Geometric mean duration | 1, 3, 6, 9, ..., 30 days |
| Seasonal probability | 15%, 30%, 45% per job |
| Seasonal windows | Individual, inclusive 90-day windows |
| Horizon and electrical scope | 364 days, all 8,736 actual hours |
| Maintained branches | Uniform sample without replacement from all 120 AC records |
| Mandatory jobs | All sampled jobs |
| Repetition seeds | 10000 through 10099, shared across parameter cells |
| Contingency exceptions | B11 and C11 only (`configs/feasibility_study_b11_c11.json`) |
| Feasible / infeasible / unresolved | 0 / 66,000 / 0 |
| Feasibility rate in every cell | 0% |

## How feasibility was established

**These are certificate-based classifications, not 66,000 full scheduling MILP solves.** The runner generates the actual random workloads, computes their duration/window diagnostics, and applies a necessary network-security condition that rules out every possible maintenance calendar. The reported number of full network scheduling MILP solves is zero. This is sufficient to determine exact infeasibility of the full formulation on these inputs; a full daily network MILP implementation is not claimed.

Buses 207 and 208 form a capacity cut. At hour index 4839 their combined demand is 296 MW, available local generation is 110 MW, and they have two 175-MW incoming branches: B12-1 and B13-2. Losing either leaves at most 175 MW of imports. Both branches are included in the contingency set. Thus even an optimistic aggregate dispatch would require

$$296\le110+175=285\quad\text{MW},$$

which fails by 11 MW.

The code enumerates every maintenance pattern on the two boundary branches and includes its base state and all remaining permitted boundary failures. With neither maintained, one extra failure leaves 175 MW. With one or both maintained, an included state has no remaining AC import. Therefore 175 MW is an upper bound on guaranteed import capacity even after choosing the best maintenance pattern. Removing internal branches cannot increase local generation or boundary import capacity. The proof applies to every job roster, duration and scheduling window, including a calendar with no maintenance.

The certificate identifies all 20 hourly violations and checks the strongest violation using both an independent two-variable supply LP and the existing preventive network dispatch LP. Both are infeasible. The certificate and every boundary maintenance pattern are saved in [security_certificate.json](../results/feasibility_sweep/security_certificate.json).

## Plots and additional diagnostics

![Full-hour feasibility heatmaps](../results/feasibility_sweep/feasibility_heatmaps.png)

The flat zero result means the baseline network restriction dominates every parameter combination. This run cannot reveal how maintenance workload changes network-feasibility rates until that underlying restriction is addressed explicitly. No additional contingency exceptions, backup supply, load changes or rating changes were introduced for the sweep.

The sampled workloads still provide a useful separate diagnostic: 2,106 workloads have at least one duration longer than its allowed window. These cases are infeasible before considering crews or power flows. This count overlaps the 66,000 network-certified failures and must not be added to it.

![Duration/window infeasibility diagnostic](../results/feasibility_sweep/window_infeasibility_heatmaps.png)

For n=20 and a 30-day geometric mean, the sampled window-infeasibility rates are 12%, 23% and 39% for seasonal probabilities of 15%, 30% and 45% respectively. These are not full MILP feasibility rates. The maximum sampled duration is 265 days; durations were never clipped or resampled.

As an independent distribution check, the theoretical probability that at least one job exceeds its own window is

$$1-\left[(1-x)(1-(1-1/\mu)^{364})+x(1-(1-1/\mu)^{90})\right]^n,$$

where x is the seasonal probability as a fraction. This uses independence of durations and seasonal flags. The corresponding theoretical rates for that n=20, mu=30 example are approximately 13.3%, 24.9% and 35.0%. They provide a check on the finite-sample window diagnostic, not on network feasibility.

The cell table saves both sampled and theoretical window rates, realized seasonal fractions, sample duration statistics, a window-failure bitmask in repetition order, and a SHA-256 hash of all sampled job records. Seeds and the complete study definition are saved in the summary, allowing every workload to be regenerated without committing hundreds of thousands of redundant job rows.

For 0 successes in 100 independent samples, the conventional two-sided 95% Clopper-Pearson interval has an upper endpoint around 3.62%. Here the universal capacity-cut proof establishes the population feasibility rate as exactly zero under the model assumptions, independently of sample uncertainty. Repetition seeds are independent within a cell; common random numbers intentionally couple comparisons across cells.

## Reproduce

After preparing the pinned source data:

```bash
python -m pip install -r requirements-plots.txt
python -m rts_maintenance sweep --config configs/feasibility_study_b11_c11.json --pilot --repetitions 10 \
  --output results/feasibility_sweep_pilot
python -m rts_maintenance sweep --config configs/feasibility_study_b11_c11.json --repetitions 100 --plots
python -m unittest discover -s tests -v
```

The pilot sampled 30 workloads to check runtime. The full run takes seconds because it validates a reusable infeasibility certificate; that timing must not be interpreted as performance of full daily network MILPs. The summary records classification timing separately from plotting. The runner refuses to label cases if its universal certificate is unavailable; a full daily network model would then be required.

Files: [cell results](../results/feasibility_sweep/cells.csv), [run summary](../results/feasibility_sweep/summary.json), [capacity-cut certificate](../results/feasibility_sweep/security_certificate.json), and standalone PNG/SVG versions of both figures in the same directory.
