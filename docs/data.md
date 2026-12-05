# Data and assumptions

## Source

The grid, generators, regional load and renewable/hydro profiles come from [GridMod/RTS-GMLC](https://github.com/GridMod/RTS-GMLC) (C. Barrows et al., "The IEEE Reliability Test System: A Proposed 2019 Update," IEEE Trans. Power Systems 35(1), 2020). `configs/source_lock.json` pins the revision and the SHA-256 of all 14 files. `fetch` refuses any download that fails its hash. `prepare` writes `data/processed/`, which git ignores. The upstream notice is in `THIRD_PARTY_RTS_GMLC_NOTICE.md`.

## Time and demand

The model uses the first 364 days of 2020 (1 January to 29 December): 52 ordinal weeks and 8,736 hours, in source-local time with no DST conversion. `prepare` splits each area's regional load to buses by nominal-load share and checks that the bus loads sum to the source total in every hour.

## Dispatch simplifications

- Lossless DC power flow on a 100 MVA base. Each AC branch has `B = 100 / (X * tap)` MW/rad (tap 0 means 1) and its continuous rating. Post-contingency limits also use the continuous rating, except in the LTE sweep (`configs/feasibility_study_lte.json`), which reads the source long-term emergency rating from `data/raw`. The model ignores STE ratings.
- The HVDC link is a lossless controllable transfer with an assumed 100 MW limit and no angle equation.
- Thermal units have constant capacity, zero minimum output, no commitment, ramps, reserves or forced outages. The `ext_unit_commitment` extension checks the commitment assumption on two weeks. Cost is linear: full-load heat rate (BTU/kWh / 1,000) times fuel price, plus VOM.
- Wind, PV, rooftop PV, hydro, run-of-river and CSP use day-ahead availability as an hourly upper bound, capped at nameplate. All of it is curtailable. The model drops hydro energy budgets and CSP storage.
- The battery and three synchronous condensers have zero active-power availability.
- Shedding costs $10,000/MWh in the dispatch oracle. The schedulers forbid shedding unless you pass `--allow-shedding`.

## Representative hours

For each week, `prepare` ranks the 168 hours by demand minus wind, PV, rooftop PV and CSP. It keeps the minimum, lower-median and maximum hours with their full nodal vectors, and assigns every other hour to the nearest representative by net load. The weights sum to 168. These three hours ignore spatial congestion, so every calendar also gets a replay on all 8,736 hours.

## Synthetic weekly instances

`suite` builds 36 instances: seeds 42/43/44, 10/20/30 jobs, 1 or 2 crews per area, and narrow or wide windows. Git tracks only the core case `data/instances/s42_j10_k2_narrow/`. `suite` regenerates the rest byte for byte.

- Each seed draws a 30-job roster from topology alone. The 10- and 20-job cases are its prefixes. Every roster includes a parallel-circuit pair per area, transformers and inter-area ties.
- Removing every selected branch at once still leaves a connected AC network. The core cases therefore never island.
- Transformers take 3 weeks. Other branches take 1 or 2 weeks, sampled from `[1, 2, 2]`. Jobs are mandatory and nonpreemptive and need one crew of their area.
- Windows surround a sequential one-crew reference calendar with 1 to 3 weeks of random slack on each side. Wide windows add 8 more weeks. The reference calendar ships as `feasible_calendar.csv` and proves feasibility, not optimality.
- Up to three synthetic work-access conflicts forbid two jobs that share a bus from overlapping. The core case has none.

**Big-M.** A path of always-available branches bounds the angle difference between a scheduled branch's endpoints by the sum of `F/B` along the path. The shortest such path times the branch's B gives its big-M. The bound holds for every calendar because the fixed subnetwork stays connected.

**Separable costs.** `screen` computes `delta[j,t] = Q_t({j}) - Q_t({})` from representative-hour dispatch and sums it over every week a start occupies. It keeps negative values.

## Files

| Path | Contents |
|---|---|
| `data/processed/` | `buses.csv`, `branches.csv`, `generators.csv`, `dc_links.csv`, `hours.csv`, `representative_hours.csv`, `hour_assignment.csv`, `availability_clipping.csv`, `hourly_arrays.npz` (`demand_mw[8736,73]`, `capacity_mw[8736,158]`, `net_load_mw[8736]`), `manifest.json` with file hashes |
| `data/instances/<case>/` | `jobs.csv` (branch, area, `duration_weeks`, `release_week`, inclusive `deadline_week`), `crews.csv`, `conflicts.csv`, `eligible_starts.csv`, `feasible_calendar.csv`, `branch_big_m.csv`, `interaction_candidates.csv`, `instance.json` (hashes), `validation.json` |
| `data/screening/<case>/` | `baseline_weekly.csv`, `single_outage_weekly.csv`, `separable_start_costs.csv`, `pair_interactions.csv`, `screening_report.json` |
| `data/opl/core10.dat` | One-based OPL data arrays for the core case. Nobody has written or compiled a `.mod` for it. |

Weeks are one-based, Python indices zero-based. Units: MW, MWh, radians, USD. Each instance manifest hashes its CSVs, so `validate` rejects any hand edit. Regenerate instead.
