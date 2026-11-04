# Transmission maintenance scheduling on RTS-GMLC

INDU 6231 project. Does pricing each transmission outage on its own give a different maintenance calendar from a model that prices simultaneous outages in a DC dispatch? The study uses the RTS-GMLC 73-bus system (120 AC branches, 158 generators, 8,736 hours of 2020) with synthetic maintenance jobs. All dollar figures are simulated operating costs under the simplified model, not historical outages.

## Findings

[docs/summary.md](docs/summary.md) collects the findings with every MILP's objective, bound, gap and size.

| Question | Result | Detail |
|---|---|---|
| Does network coupling change the calendar? | Yes. The network-aware calendar costs $7,762 less over the full year for 10 jobs, $23,518 less for 20 and $34,151 less for 30. Every calendar serves all load. | [planned_topology.md](docs/planned_topology.md) |
| Is the exact weekly-configuration MILP faster? | For 10 jobs it solves in 0.01 s plus 7 s of pricing, against 109 s for the direct big-M MILP, with the same optimum. | [formulation.md](docs/formulation.md) |
| Does a three-hour-per-week model price cost well? | No. It predicts a negative increment where the full-hour replay finds a positive one. The relative ranking holds. | [planned_topology.md](docs/planned_topology.md) |
| Can the schedule meet preventive N-1? | Only with four exceptions (B11, C11, B12-1, B13-2). Strict N-1 fails 172 baseline hours before any maintenance, when B11 or C11 trips and islands bus 207 or 307. With the exceptions, the 10-job secure calendar passes all 8,736 hours, at $30.0M of security dispatch. | [n_minus_one.md](docs/n_minus_one.md) |
| How often does a random daily workload admit a feasible calendar? | 18.9% of 66,000 under the current policy, from 81% at 1 job to 1% at 20. Twenty-two branches can never come out under zero-shedding N-1, so job count drives the rate. The B11/C11 policy gave 0%. | [feasibility_sweep.md](docs/feasibility_sweep.md) |

## Run

Python 3.11+.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m rts_maintenance fetch        # pinned, hash-checked RTS-GMLC files -> data/raw
python -m rts_maintenance prepare      # network + hourly arrays -> data/processed
python -m rts_maintenance suite        # 36 synthetic weekly instances -> data/instances
python -m rts_maintenance screen       # single-outage costs for the core case
python -m unittest discover -s tests

python -m rts_maintenance optimize --full-hours                      # direct vs separable, 10 jobs (~2 min)
python -m rts_maintenance optimize-configurations --full-hours       # exact configuration MILP
python -m rts_maintenance benchmark-sizes --jobs 20 30               # 20/30 jobs
python -m rts_maintenance audit-security --full-hours                # N-1 baseline, current policy
python -m rts_maintenance optimize-configurations --n-minus-one --full-hours
python -m rts_maintenance sweep --output results/feasibility_sweep_pocket_exceptions --plots   # ~70 min on 13 cores; needs requirements-plots.txt
```

`python -m rts_maintenance --help` lists the rest (`validate`, `smoke`, `export-opl`, `generate-daily`, `experiment-grid`). Git tracks only the core instance `data/instances/s42_j10_k2_narrow/` and the summary results in `results/`. The commands above regenerate everything else. CI (`.github/workflows/data-validation.yml`) runs the full pipeline and the tests.

## Layout

| Path | Contents |
|---|---|
| `rts_maintenance/` | `source`/`prepare` (data), `synthesize`/`experiments` (instances), `power` (DC dispatch LP), `security` (N-1), `scheduling` (direct MILP), `configuration` (configuration MILP), `benchmarks`, `sweep` + `daily` (feasibility sweep), `opl` |
| `configs/` | Source lock, sweep configs (current and B11/C11) |
| `results/` | `core10*`, `core20_configuration`, `core30_configuration` (no N-1); `n_minus_one` (strict), `n_minus_one_exceptions` (B11/C11), `n_minus_one_pocket_exceptions` (current); `feasibility_sweep` (B11/C11), `feasibility_sweep_pocket_exceptions` (current) |
| `docs/` | [summary](docs/summary.md), [data](docs/data.md), [formulation](docs/formulation.md), [planned topology](docs/planned_topology.md), [N-1](docs/n_minus_one.md), [sweep](docs/feasibility_sweep.md) |

## Limits

Lossless DC flow, continuous ratings, linear costs, no commitment, storage or reserves, and three representative hours per week inside the optimizers. Solvers prove optimality on representative hours only. Full-hour replays prove feasibility and realized cost. The OPL export holds data only, and no CPLEX `.mod` exists. Upstream attribution is in `THIRD_PARTY_RTS_GMLC_NOTICE.md`.
