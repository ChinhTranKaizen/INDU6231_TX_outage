# Transmission maintenance scheduling on RTS-GMLC

INDU 6231 project. Does pricing each transmission outage on its own give a different maintenance calendar from a model that prices simultaneous outages in a DC dispatch? The study uses the RTS-GMLC 73-bus system (120 AC branches, 158 generators, 8,736 hours of 2020) with synthetic maintenance jobs. All dollar figures are simulated operating costs under the simplified model, not historical outages.

The final report is [report/final_report.pdf](report/final_report.pdf). [docs/summary.md](docs/summary.md) collects the core findings with every MILP's objective, bound, gap and size.

## Findings

| Question | Result | Detail |
|---|---|---|
| Q1. Does pricing overlapping outages together give a cheaper calendar than adding up single-outage costs? | Barely. Priced exactly on all 8,736 hours, the network-aware calendar beats or ties the separable one, by $0 to $7.8k a year per 10-job instance, under 0.01% of annual cost. Pricing all hours instead of three per week is worth $4.9k to $95.9k. | [report](report/final_report.pdf), [planned_topology.md](docs/planned_topology.md) |
| Do three representative hours per week price cost well? | No. They predict negative increments where the full-year replay finds positive ones, and the calendar they make network-aware beats the separable one over the full year in only 6 of 12 instances. | [planned_topology.md](docs/planned_topology.md) |
| Is the exact configuration MILP faster? | For 10 jobs it solves at the root in 0.01 s plus 7 s of pricing, against 109 s for the direct big-M MILP, with the same optimum. Lazy pricing certifies the full-hour optimum with 6 to 23% of the LPs. | [formulation.md](docs/formulation.md) |
| Do dispatching rules work? | Against the representative-hour optimum replayed over the year, the separable greedy lands within $17k and cost-blind EDD at 1.5 to 5.2 times the optimal increment. Local search with pair moves closes the gap on the core tables. | report, Section 7.2 |
| What is worth more than coordination? | Flexibility. On the core case, wide windows save $90.4k, four weeks of slack $24.5k and free job splits $9.3k, against $2.0k for pricing outages together. | report, Section 7.5 |
| Q2. Can the schedule meet preventive N-1? | Only with four exceptions (B11, C11, B12-1, B13-2). Strict N-1 fails 172 baseline hours before any maintenance, when B11 or C11 trips and islands bus 207 or 307. With the exceptions, the 10-job secure calendar passes all 8,736 hours, at about $30.0M of security dispatch. | [n_minus_one.md](docs/n_minus_one.md) |
| How often does a random daily workload admit a feasible calendar? | 18.9% of 66,000 under the current policy, from 81% at 1 job to 1% at 20. Twenty-six branches can never come out for a day under zero-shedding N-1 (22 fail in every hour, four more in some hour of every day), and no feasible workload contains one, so job count drives the rate. The B11/C11 policy gave 0%. | [feasibility_sweep.md](docs/feasibility_sweep.md) |

## Setup

Python 3.11+. Run every command from the repository root.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # NumPy, SciPy
pip install -r requirements-plots.txt    # adds matplotlib, for figures and sweep heatmaps
python -m rts_maintenance fetch          # pinned, hash-checked RTS-GMLC files -> data/raw
python -m rts_maintenance prepare        # network + hourly arrays -> data/processed
python -m rts_maintenance suite          # 36 synthetic weekly instances -> data/instances
python -m rts_maintenance screen         # single-outage costs for the core case -> data/screening/core10
python -m unittest discover -s tests     # 41 tests, a few seconds
```

Git tracks only the core instance `data/instances/s42_j10_k2_narrow/` and the result summaries in `results/`. The commands regenerate everything else. Each instance stores SHA-256 hashes of its files and of the processed data, so `validate` rejects hand edits. CI (`.github/workflows/data-validation.yml`) runs the pipeline on short settings and the tests.

## Reproduce the final report

The report's experiments ran with Python 3.12.8, SciPy 1.17.0 (HiGHS) and NumPy 2.3.5 on an Apple M4 Max with 14 cores. Each table and figure caption in the report cites the `results/` folder it comes from. Run the blocks in order, since later steps read earlier results.

**Core MILPs (report Section 7.1)**

```bash
python -m rts_maintenance optimize --full-hours                  # direct big-M vs separable, 10 jobs (~2 min) -> results/core10
python -m rts_maintenance optimize-configurations --full-hours   # configuration MILP -> results/core10_configuration
python -m rts_maintenance benchmark-sizes --jobs 20 30           # -> results/core{20,30}_configuration, results/larger_case_benchmark.json
python -m rts_maintenance.motivating_example                    # A25/C29 interactions in the introduction -> results/motivating_example.json
```

**Heuristics, sensitivity and full-hour pricing (Sections 7.2 to 7.4)**

```bash
python -m rts_maintenance heuristics                             # EDD and greedy rules, 10/20/30 jobs -> results/heuristics
python -m rts_maintenance sensitivity                            # 12 ten-job instances (screens each one) -> results/sensitivity
python -m rts_maintenance full-hour s42_j10_k1_narrow s42_j10_k2_narrow s43_j10_k1_narrow \
    s43_j10_k2_narrow s44_j10_k1_narrow s44_j10_k2_narrow        # all 8,736 hours priced -> results/sensitivity_full_hour
python -m rts_maintenance.ext_hour_generation                    # lazy exact pricing
python -m rts_maintenance.ext_column_generation                  # price-and-branch, five cases
python -m rts_maintenance.ext_local_search rep                   # core 10/20/30, representative-hour tables
python -m rts_maintenance.ext_local_search full                  # core 10, full-hour table
python -m rts_maintenance.ext_local_search grid                  # descent on the other eleven 10-job instances
python -m rts_maintenance.ext_local_search summary
```

**Scheduling variants (Section 7.5)**

```bash
python -m rts_maintenance.ext_tardiness ; python -m rts_maintenance.ext_tardiness --full
python -m rts_maintenance.ext_tardiness_report                   # table.json and results/extensions/tardiness/tardiness_pareto.pdf
python -m rts_maintenance.ext_preemption                         # six narrow instances, representative hours
python -m rts_maintenance.ext_preemption --full-hour-core
python -m rts_maintenance.ext_preemption --full-hour --instances s42_j10_k1_narrow s43_j10_k1_narrow s44_j10_k1_narrow
python -m rts_maintenance.ext_preemption --summarize
python -m rts_maintenance.ext_operating_rules --full-hour-core
python -m rts_maintenance.ext_operating_rules_report
python -m rts_maintenance.ext_generator_maintenance --full-hour-pricing
python -m rts_maintenance.ext_stochastic robust_full             # full-hour buffered calendars (slow)
python -m rts_maintenance.ext_stochastic                         # 500 overrun scenarios
python -m rts_maintenance.ext_unit_commitment --weeks 9 10
```

Each extension module writes to `results/extensions/<name>/`.

**Preventive N-1, rating policy, AC check and daily sweep (Sections 7.6 to 7.8)**

```bash
python -m rts_maintenance audit-security --full-hours                          # baseline, current four-exception policy
python -m rts_maintenance optimize-configurations --n-minus-one --full-hours   # -> results/n_minus_one_pocket_exceptions
python -m rts_maintenance.lte_replay                                    # secure calendar replayed under LTE ratings -> results/n_minus_one_lte
python -m rts_maintenance.ext_corrective_n1 all                                # corrective (priced shedding) alternative
python -m rts_maintenance.ext_ac_check                                         # AC power flow of DC dispatches
python -m rts_maintenance sweep --output results/feasibility_sweep_pocket_exceptions --plots   # ~70 min on 13 cores
python -m rts_maintenance sweep --config configs/feasibility_study_lte.json --output results/feasibility_sweep_lte --plots
```

[n_minus_one.md](docs/n_minus_one.md) and [feasibility_sweep.md](docs/feasibility_sweep.md) give the commands for the earlier policies (strict N-1, B11/C11 only).

**Figures**

```bash
python report/make_figures.py          # gantt_core10, sweep_rates
python report/make_result_figures.py   # representative_week, calendar_gaps, pricing_and_levers
```

Both write to `report/figures/`. `python -m rts_maintenance --help` lists the remaining commands (`validate`, `smoke`, `export-opl`, `generate-daily`, `experiment-grid`).

## Layout

| Path | Contents |
|---|---|
| `rts_maintenance/` | Core package. `source`, `prepare`: data. `synthesize`: weekly instances. `power`: DC dispatch LP and single-outage screening. `scheduling`: direct big-M and separable MILPs. `configuration`: configuration MILP. `security`: preventive N-1. `benchmarks`: 20/30 jobs. `heuristics`, `sensitivity`: dispatching rules, 12-instance grid, full-hour runs. `experiments`, `daily`, `sweep`: daily feasibility sweep. `opl`: OPL data export. `io`: CSV/JSON helpers. |
| `rts_maintenance/ext_*.py` | The report's extensions: `hour_generation` (lazy pricing), `column_generation`, `local_search`, `tardiness`, `preemption`, `operating_rules`, `generator_maintenance`, `stochastic` (overruns), `unit_commitment`, `corrective_n1`, `ac_check`. `*_report.py` files build summary tables from saved runs. |
| `tests/` | Data preparation, instance validity, dispatch and N-1 LPs, capacity cuts, sweep classifier |
| `configs/` | `source_lock.json` (pinned upstream files), sweep definitions: `feasibility_study.json` (current, four exceptions), `feasibility_study_lte.json` (LTE ratings), `feasibility_study_b11_c11.json` (earlier policy) |
| `data/instances/s42_j10_k2_narrow/` | Core 10-job instance (seed 42, two crews per area, narrow windows) |
| `results/core10*`, `core20_configuration`, `core30_configuration`, `larger_case_benchmark.json` | Core MILPs, no N-1 |
| `results/heuristics`, `sensitivity`, `sensitivity_full_hour` | Dispatching rules, 12-instance grid, full-hour pricing |
| `results/extensions/<name>/` | One folder per extension module |
| `results/n_minus_one*` | Preventive N-1: strict (`n_minus_one`), B11/C11 excepted (`_exceptions`), current four exceptions (`_pocket_exceptions`) |
| `results/feasibility_sweep*` | Daily sweep: B11/C11 (`feasibility_sweep`), current policy (`_pocket_exceptions`), LTE ratings (`_lte`) |
| `report/` | `final_report.tex`/`.pdf`, `references.bib`, the two figure scripts and `figures/` |
| `docs/` | [summary](docs/summary.md), [data](docs/data.md), [formulation](docs/formulation.md), [planned topology](docs/planned_topology.md), [N-1](docs/n_minus_one.md), [sweep](docs/feasibility_sweep.md) |

## Limits

Lossless DC flow, continuous ratings, linear costs, no commitment, storage or reserves. Most optimizers price three representative hours per week; lazy pricing certifies full-hour optima for seven 10-job instances, and the 20- and 30-job results rest on representative hours. Full-hour replays prove feasibility and realized cost. The OPL export holds data only, and no CPLEX `.mod` exists. Upstream attribution is in `THIRD_PARTY_RTS_GMLC_NOTICE.md`.
