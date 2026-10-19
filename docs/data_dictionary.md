# Data dictionary and model mapping

All CSV files use UTF-8, a header row, comma delimiters and a period as the decimal separator. Weeks are one-based; Python array indices are zero-based. Power is MW, energy is MWh, angles are radians, and money is USD.

## Maintenance instance files

| File | Fields and meaning | Scheduling model use |
|---|---|---|
| `instance.json` | Seed, experiment parameters, origins, assumptions, input hashes | Instance identity and provenance |
| `jobs.csv` | `job_id`, source `branch_id`, `crew_area`, integer `duration_weeks`, `crew_demand`, duration origin, `release_week`, inclusive `deadline_week` | Job set, processing times, machine eligibility and windows |
| `crews.csv` | `area`, `week`, `available_crews` | Weekly area capacity |
| `conflicts.csv` | `job_1`, `job_2`, reason, origin | No overlap of the two jobs in any week |
| `eligible_starts.csv` | `job_id`, `start_week` | Allowed binary start variables |
| `feasible_calendar.csv` | One `start_week` and area-local `crew_number` per job | Scheduling feasibility certificate |
| `branch_big_m.csv` | Source `branch_id`, angle difference bound, `big_m_mw`, method | Conditional DC branch equations |
| `interaction_candidates.csv` | Pair IDs and branches, certified overlap flag, cost-verification flag | Topology candidates; numeric evidence is in the separate screening outputs |
| `validation.json` | Structural/scheduling validation result and scope | Audit result |

The source manifest is bound to each instance by a SHA-256 hash. The instance manifest lists hashes of its CSV inputs. Editing a CSV invalidates the manifest; regenerate rather than silently adjusting it.

## Processed grid and hourly inputs

| File | Meaning |
|---|---|
| `buses.csv` | Ordered bus IDs, areas, nominal loads and within-area load shares |
| `branches.csv` | Ordered AC branch IDs/endpoints, areas, reactances, taps, MW/rad coefficients and continuous ratings |
| `generators.csv` | Ordered generator IDs/buses/types, nameplate, linear cost and modeled treatment |
| `dc_links.csv` | Separate controllable transfer endpoints, assumed capacity and origin |
| `hours.csv` | Index, ordinal week, hour-in-week and interval-start timestamp |
| `representative_hours.csv` | Week, selected actual hour index, role and weight in hours |
| `hour_assignment.csv` | Assignment of each original modeled hour to its representative |
| `availability_clipping.csv` | Profile hours above nameplate and maximum excess |
| `hourly_arrays.npz` | `demand_mw[8736,73]`, `capacity_mw[8736,158]`, `net_load_mw[8736]`; columns follow ordered CSV indices |
| `manifest.json` | Source revision, modeling assumptions, dimensions, calendar and file hashes |

Load NPZ files with `numpy.load(path, allow_pickle=False)`. Each representative uses the corresponding row of both hourly matrices; never sort one matrix without the other.

## Screening outputs

| File | Meaning |
|---|---|
| `baseline_weekly.csv` | Weighted intact-network cost in USD and shedding in MWh per week |
| `single_outage_weekly.csv` | Branch, week, incremental cost in USD, total shedding in MWh |
| `separable_start_costs.csv` | Job/start coefficient across the job's full duration, in USD |
| `pair_interactions.csv` | Actual-hour pair nonadditivity in USD/hour; pair-only electrical states |
| `screening_report.json` | Input hashes, LP count, residuals, scope and summary |

Only `s42_j10_k2_narrow` is pre-screened. Screening other crew/window cases must be explicitly regenerated with the appropriate instance before export, even where individual weekly costs can be reused scientifically.

## OPL export

`data/opl/core10.dat` contains data parameters, not a `.mod` implementation. It has not been compiled with CPLEX. Declare corresponding dimensions in the future model. Indices in this export are one-based.

- Scalar dimensions: `nJobs`, `nWeeks`, `nAreas`, `nHours`, `nBuses`, `nBranches`, `nGenerators`, `nDC`, `nConflicts`; also `voll`.
- Job vectors: `jobBranch`, `jobArea`, `duration`, `release`, `deadline`.
- Job by week: `allowedStart`, `startCost`. Fix start variables to zero wherever `allowedStart` is zero. The zero cost outside the allowed window is a placeholder, not permission to start there.
- Area by week: `crewCapacity`. Conflict vectors: `conflictJob1`, `conflictJob2`.
- AC branch vectors: `branchFrom`, `branchTo`, `branchB`, `branchRating`, `branchJob`, `branchBigM`. `branchJob=0` means a permanently available branch and its big-M placeholder is zero.
- Generator vectors: `generatorBus`, `generatorCost`; generator by representative hour: `generatorCapacity`.
- DC vectors: `dcFrom`, `dcTo`, `dcCapacity`. Treat these as controllable transfers, with no AC angle equation.
- Representative vectors: `hourWeek`, `hourWeight`. Bus by representative hour: `demand`.

For a scheduled branch, use its job's weekly activity to turn off flow and relax its angle equation. For an unscheduled branch, enforce its ordinary DC equation. Fix a reference bus angle, bound shedding by nodal demand, and keep generation nonnegative and below hourly availability. The generator's nameplate does not replace its hourly availability.
