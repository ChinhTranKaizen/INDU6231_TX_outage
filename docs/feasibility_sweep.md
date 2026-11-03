# Daily feasibility sweep

> The sweep ran under the B11/C11 exception policy (`configs/feasibility_study_b11_c11.json`, hash recorded in `results/feasibility_sweep/summary.json`). Under the current four-exception policy, the capacity-cut certificate fails and the runner refuses `configs/feasibility_study.json`. See [n_minus_one.md](n_minus_one.md).

## Design

`generate-daily` draws random daily workloads without conditioning on feasibility. It replaces the guaranteed-feasible weekly instances for this experiment.

| Factor | Values |
|---|---|
| Mandatory jobs n | 1 to 20 |
| Mean duration mu | 1, 3, 6, 9, ..., 30 days, geometric with p = 1/mu |
| Seasonal probability x | 15%, 30%, 45% per job |
| Seasonal window | 90 days with a uniform start in days 1-275. Other jobs get the full 364 days. |
| Branches | Uniform without replacement from all 120 AC branches |
| Crews | Two per area. Each job needs one from its branch's from-bus area. |

That gives 20 x 11 x 3 = 660 cells with 100 repetitions each (seeds 10000-10099). The generator never clips durations, resamples impossible draws or filters branches. Common random numbers (shared parent draws, inverse-CDF durations, nested seasonal flags) pair the cells for comparison. `experiment-grid` writes the cell list.

## Result under B11/C11: 0 of 66,000 feasible

The runner proves every workload infeasible from one schedule-independent certificate. It solves no daily scheduling MILP.

Buses 207 and 208 form a cut with 110 MW of local CTs and two 175 MW import lines, B12-1 and B13-2, both in the B11/C11 contingency set. At hour 4839 the pocket needs 296 MW. With both lines in service, one failure leaves 175 MW. With either line planned out, some included state leaves no import at all. Hence

$$296 \le 110 + 175 = 285 \text{ MW}$$

fails by 11 MW under every calendar, including the empty one. The certificate lists all 20 violating hours and checks the worst with an independent two-variable LP and with the full preventive dispatch LP (`results/feasibility_sweep/security_certificate.json`).

![Feasibility heatmaps](../results/feasibility_sweep/feasibility_heatmaps.png)

Separately, 2,106 workloads hold a job longer than its own window, which makes them infeasible under any network policy. These overlap the 66,000 and do not add to them. At n = 20 and mu = 30, the sampled rates are 12%, 23% and 39% for x = 15/30/45%, against theoretical rates of 13.3%, 24.9% and 35.0% from

$$1-\left[(1-x)(1-(1-1/\mu)^{364})+x(1-(1-1/\mu)^{90})\right]^n.$$

![Window infeasibility](../results/feasibility_sweep/window_infeasibility_heatmaps.png)

`cells.csv` stores per-cell window rates, realized seasonal fractions, duration statistics and a hash of the sampled jobs. Seeds and the config regenerate every workload.

## Reproduce

```bash
python -m pip install -r requirements-plots.txt
python -m rts_maintenance sweep --config configs/feasibility_study_b11_c11.json --repetitions 100 --plots
```

The run takes seconds because it validates one certificate. That speed says nothing about a daily network MILP.
