# Transmission maintenance scheduling on RTS-GMLC

INDU 6231 project. Does pricing each transmission outage on its own give a different maintenance calendar from a model that prices simultaneous outages in a DC dispatch? The study uses the RTS-GMLC 73-bus system (120 AC branches, 158 generators, 8,736 hours of 2020) with synthetic maintenance jobs. All dollar figures are simulated operating costs under the simplified model, not historical outages.

## Findings

| Question | Result | Detail |
|---|---|---|
| Does network coupling change the calendar? | Yes. The network-aware calendar costs $7,762 less over the full year for 10 jobs, $23,518 less for 20 and $34,151 less for 30. Every calendar serves all load. | [results.md](docs/results.md) |
| Is the exact weekly-configuration MILP faster? | For 10 jobs it solves in 0.01 s plus 7 s of pricing, against 109 s for the direct big-M MILP, with the same optimum. | [formulation.md](docs/formulation.md) |
| Does a three-hour-per-week model price cost well? | No. It predicts a negative increment where the full-hour replay finds a positive one. The relative ranking holds. | [results.md](docs/results.md) |
| Can the schedule meet preventive N-1? | Only with four exceptions (B11, C11, B12-1, B13-2). Strict N-1 fails 172 baseline hours before any maintenance, when B11 or C11 trips and islands bus 207 or 307. With the exceptions, the 10-job secure calendar passes all 8,736 hours, at $30.0M of security dispatch. | [n_minus_one.md](docs/n_minus_one.md) |
| How often does a random daily workload admit a feasible calendar? | 0 of 66,000 under the B11/C11 policy, proven by a capacity cut at buses 207/208. The current policy removes that proof and needs a daily network MILP the repo lacks. | [feasibility_sweep.md](docs/feasibility_sweep.md) |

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
python -m rts_maintenance sweep --plots                                 # B11/C11 config; needs requirements-plots.txt
```

`python -m rts_maintenance --help` lists the rest (`validate`, `smoke`, `export-opl`, `generate-daily`, `experiment-grid`). Git tracks only the core instance `data/instances/s42_j10_k2_narrow/` and the summary results in `results/`. The commands above regenerate everything else. CI (`.github/workflows/data-validation.yml`) runs the full pipeline and the tests.

## Layout

| Path | Contents |
|---|---|
| `rts_maintenance/` | `source`/`prepare` (data), `synthesize`/`experiments` (instances), `power` (DC dispatch LP), `security` (N-1), `scheduling` (direct MILP), `configuration` (configuration MILP), `benchmarks`, `sweep`, `opl` |
| `configs/` | Source lock, sweep configs (current and B11/C11) |
| `results/` | `core10*`, `core20_configuration`, `core30_configuration` (no N-1); `n_minus_one` (strict), `n_minus_one_exceptions` (B11/C11), `n_minus_one_pocket_exceptions` (current); `feasibility_sweep` |
| `docs/` | [data](docs/data.md), [formulation](docs/formulation.md), [results](docs/results.md), [N-1](docs/n_minus_one.md), [sweep](docs/feasibility_sweep.md) |

## Limits

Lossless DC flow, continuous ratings, linear costs, no commitment, storage or reserves, and three representative hours per week inside the optimizers. Solvers prove optimality on representative hours only. Full-hour replays prove feasibility and realized cost. The OPL export holds data only, and no CPLEX `.mod` exists. Upstream attribution is in `THIRD_PARTY_RTS_GMLC_NOTICE.md`.
