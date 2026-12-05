# Daily feasibility sweep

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

That gives 20 x 11 x 3 = 660 cells with 100 repetitions each (seeds 10000-10099). The generator never clips durations, resamples impossible draws or filters branches. Common random numbers (shared parent draws, inverse-CDF durations, nested seasonal flags) pair the cells for comparison. A workload is **feasible** when some calendar meets every window and crew limit and passes preventive N-1 with zero shedding in all 8,736 hours.

## Classifier (`rts_maintenance/daily.py`)

Logic-based Benders on a daily grid.

1. **Single-outage table.** One secure LP per hour for the intact network and each one-branch planned outage: 1,057,056 LPs, 299 s on 13 processes.
2. **Capacity cuts.** For every connected group C of up to 9 buses with at most 4 boundary lines, and every subset U of those lines planned out, the code bounds secure import by min(sum R, min over non-excepted k in R of sum R minus k) plus HVDC, with R the boundary lines still in service. Injections stay fixed across contingencies, and every surviving line keeps its rating, so the bound holds for any dispatch. Planning out more lines only lowers it, so a cut on U holds for every calendar that has U out on that day. The code keeps 113 minimal cuts (`capacity_cuts.json`) and refuses to run if any single-branch cut claims an hour the LP table finds feasible.
3. **Master MILP.** Start-day binaries with windows, two crews per area, the capacity cuts, and a penalty that spreads jobs apart.
4. **Check.** Every day of the proposed calendar goes to the secure LP under that day's outage set, peak hour first. A failing set S on day t adds the exact-set cut "the active set on day t is not exactly S". That cut assumes nothing about supersets, because removing a branch can relieve or create overloads in DC flow. The code also probes S at the peak hour of every other day in its jobs' common window and cuts the failures.
5. **Verdict.** A calendar whose days all pass is a full-hour witness. A master that turns infeasible proves no calendar exists. A re-solve without network cuts then attributes the failure to crews or to the network. A workload that hits its time limit is unresolved.

`sweep` parallelizes over (mu, x, seed) tasks, appends every verdict to `workloads.jsonl`, and resumes from it. `workloads_meta.json` pins the study definition and data hash. A rerun with a different definition stops, and unresolved workloads get retried.

## Result under B11, C11, B12-1 and B13-2 (current policy)

| Outcome | Workloads |
|---|---:|
| Feasible, with a full-hour witness calendar | 12,496 (18.9%) |
| Infeasible: a capacity cut blocks every start of some job | 51,270 |
| Infeasible: a duration exceeds its window | 2,106 |
| Infeasible: windows and crews allow a calendar, network cuts exclude all of them | 87 |
| Unresolved after 1,800 s | 41 |

![Feasibility heatmaps](../results/feasibility_sweep_pocket_exceptions/feasibility_heatmaps.png)

Job count drives the result. Duration and seasonality move it by a few points. Twenty-two branches (A3-A5, A8-A10, A19, A23, B3-B5, B8-B10, B19, B23, C3-C5, C8-C10) fail N-1 in all 8,736 hours when planned out alone. Removing any of them leaves a load-heavy bus group on one remaining line, and that line's loss must strand no load. C12-1/C13-2 fail 7,284 hours and C19/C23 fail 5,513 for the same reason, with at least one failing hour on every day, so the daily model can never maintain these 26 branches. No feasible workload contains one. The feasible rate tracks the chance that a workload draws none of the 26:

| n | 1 | 2 | 5 | 10 | 15 | 20 |
|---|---:|---:|---:|---:|---:|---:|
| Feasible | 80.9% | 59.9% | 33.1% | 8.6% | 3.8% | 1.0% |
| P(none of the 26), C(94,n)/C(120,n) | 78.3% | 61.2% | 28.8% | 7.8% | 2.0% | 0.5% |
| Sampled draws avoiding the 26 | 81.0% | 60.0% | 34.1% | 9.0% | 4.0% | 1.0% |

The sweep therefore measures topology more than scheduling difficulty. Excluding the 26 branches from sampling, or allowing post-contingency shedding at radial load, would let crews and windows show.

**Checks.** An independent replay rebuilt 200 sampled witnesses (100 random, 100 that needed multi-outage LPs) and solved all 8,736 hours of each with fresh LPs. All passed windows, crews and N-1, with up to 6 simultaneous outages. The window count matches the B11/C11 run exactly, which confirms identical draws.

**Unresolved.** Nine come from seed 10049 with 5-6 jobs, where B17 and C2 fail together on scattered days and the cut loop does not converge in 1,800 s. Thirty-two come from seed 10095 with 16-18 jobs, where the master finds no calendar in time and no LP runs. Those look like crew packing. `cells.csv` counts unresolved workloads as infeasible for the lower Clopper-Pearson bound and as feasible for the upper.

**Cost.** The first pass took 70 minutes on 13 processes. The retry of 48 unresolved workloads at 1,800 s took another 2.6 hours and settled 7. In total: 13,435 master MILPs and 647,140 classifier LPs. `summary.json` records the config hash at run time. The config's `status` field changed afterwards.

## LTE post-contingency ratings, B11 and C11 excepted

`configs/feasibility_study_lte.json` (`results/feasibility_sweep_lte/`) keeps the same 66,000 workloads but limits post-contingency flows by the source long-term emergency (LTE) rating, and excepts only B11 and C11. Base-case flows keep the continuous rating. One surviving pocket line then carries the 186 MW the 207/208 pocket must import, so the intact network passes N-1 in every hour without excepting B12-1 and B13-2.

| Outcome | Workloads |
|---|---:|
| Feasible | 12,049 (18.3%) |
| Infeasible: a capacity cut blocks every start of some job | 51,798 |
| Infeasible: a duration exceeds its window | 2,106 |
| Infeasible: windows and crews allow a calendar, network cuts exclude all of them | 12 |
| Unresolved | 35 |

The pooled rate falls from 18.9% to 18.3%. Planning out B12-1 or B13-2 alone now fails 7,346 hours, because the other line becomes a bridge and (P2) forces its flow to zero. The run keeps 98 capacity cuts instead of 113.

## Earlier policy: B11 and C11 only, 0 of 66,000 feasible

Under `configs/feasibility_study_b11_c11.json` (`results/feasibility_sweep/`), one schedule-independent certificate classified every workload, and the runner solved no MILP. Buses 207 and 208 hold 110 MW of local CTs and import over B12-1 and B13-2 (175 MW each), both then in the contingency set. At hour 4839 the pocket needs 296 MW, and 296 > 110 + 175 = 285 MW under every calendar, including the empty one. The certificate lists all 20 violating hours and checks the worst with a two-variable LP and the full preventive dispatch LP (`security_certificate.json`).

The 2,106 window failures appear in both runs. At n = 20 and mu = 30, the sampled rates are 12%, 23% and 39% for x = 15/30/45%, against theoretical rates of 13.3%, 24.9% and 35.0% from

$$1-\left[(1-x)(1-(1-1/\mu)^{364})+x(1-(1-1/\mu)^{90})\right]^n.$$

![Window infeasibility](../results/feasibility_sweep/window_infeasibility_heatmaps.png)

## Reproduce

```bash
python -m pip install -r requirements-plots.txt
python -m rts_maintenance sweep --output results/feasibility_sweep_pocket_exceptions --workers 13 --plots
python -m rts_maintenance sweep --config configs/feasibility_study_lte.json \
  --output results/feasibility_sweep_lte --plots
python -m rts_maintenance sweep --config configs/feasibility_study_b11_c11.json \
  --output results/feasibility_sweep --plots
```

`workloads.jsonl` and the single-outage table stay out of git. The first command rebuilds them, and seeds plus the config regenerate every workload.
