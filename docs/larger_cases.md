# Larger-case benchmarks and line-flow limits

The 20- and 30-job cases use the same source network and hourly profiles as the first 10-job case: seed 42, two crews in each of the three areas, narrow maintenance windows, mandatory nonpreemptive jobs, and zero permitted load shedding. The same exact weekly-configuration MILP is used, with a 120-second limit for the master solve. The direct big-M formulation was not rerun for these larger benchmarks.

## Computation

| Jobs | Start binaries | Joint weekly combinations | Joint-cost preparation | MILP solve | Reported gap |
|---|---:|---:|---:|---:|---:|
| 20 | 99 | 3,126 | 38.62 s | 0.054 s | 0.0% |
| 30 | 147 | 5,809 | 73.94 s | 0.105 s | 0.0% |

Both solves established the representative-hour optimum. Preparing joint network dispatch costs dominates the master solve time. The narrow windows leave at most 11 candidate jobs eligible to be active in any week, and crew/exclusion constraints prune the combinations further. This explains why enumeration remains practical here; the result is not a scalability guarantee for broad windows with many simultaneously eligible jobs.

Preprocessing, solver time, screening and full-hour replay are separate costs. The displayed MILP times do not include preparation or replay. The 30-job individual-outage coefficients were computed with 4,872 dispatch LPs; the 20-job coefficients were filtered exactly from the verified unchanged nested prefix. Their derivation is recorded in the screening report.

## Full-hour comparison

Every final calendar was replayed over all 8,736 modeled hours. These figures are incremental generation operating costs relative to the intact network, in USD; they are not total labor or repair expenditures.

| Jobs | Individually priced calendar | Network-aware calendar | Reduction in cost | Load shed, both calendars |
|---|---:|---:|---:|---:|
| 20 | $48,094.34 | $24,576.66 | $23,517.68 | 0 MWh |
| 30 | $284,487.76 | $250,336.82 | $34,150.94 | 0 MWh |

The proof of optimality concerns the three-representative-hours-per-week model. Full-hour replay confirms feasibility and the displayed relative improvement, but does not prove full-hour optimality. The representative-hour model still misestimates absolute incremental costs; temporal refinement remains necessary. Adding mandatory outages can sometimes reduce dispatch costs through topology changes, so the operating-cost increment need not increase monotonically with the number of jobs.

## Are line limits imposed?

Yes. The fixed-outage DC LP bounds every in-service AC branch between minus and plus its continuous RTS-GMLC rating. Maintained branches have exactly zero permitted flow and their ordinary angle equation is removed. The direct MILP represents the same rule with conditional constraints. The separate controllable HVDC transfer is bounded at the explicitly assumed +/-100 MW.

The configuration master can select only combinations whose dispatch LPs satisfy these limits at all representative hours. Full-hour replay checks the selected schedules at every modeled hour. The oracle explicitly raises an error for an AC or HVDC flow violation above 1e-5 MW. Every evaluation records a flow_audit object.

| Jobs | Calendar | Maximum AC loading | Maximum AC violation | Maximum HVDC violation | Maximum flow on a maintained branch |
|---|---|---:|---:|---:|---:|
| 20 | Network-aware | 100.000000% | 0 MW | 0 MW | 0 MW |
| 20 | Individually priced | 100.000000% | 0 MW | 0 MW | 0 MW |
| 30 | Network-aware | 100.000000% | 0 MW | 0 MW | 0 MW |
| 30 | Individually priced | 100.000000% | 0 MW | 0 MW | 0 MW |

Some lines reach their ratings, so the limit may bind; reaching 100% loading is permitted. These checks cover the planned network topology. No additional N-1 contingency, AC voltage/reactive-power constraint, dynamic rating or emergency rating is introduced by this audit.

## Is an LODF matrix used?

These original planned-topology runs compute redistribution directly from the changed DC network and generator redispatch, without an explicit LODF matrix. LODFs describe a single-outage response with injections held fixed; simultaneous outages require appropriate multiple-outage treatment or recomputation. The later optional [N-1 extension](n_minus_one.md) uses LODFs recomputed for each planned topology and checks islanding explicitly; it reports infeasibility of the strict annual security problem on the current inputs.

## Reproduce and inspect

    python -m rts_maintenance benchmark-sizes --jobs 20 30 --time-limit 120

The command prepares missing screening coefficients and performs full-hour validation. Results are in results/core20_configuration and results/core30_configuration, including calendars, complete weekly joint-cost tables, solver records, comparison.json and weekly evaluations. The aggregate index is results/larger_case_benchmark.json. All 19 local tests passed, including the new explicit AC/HVDC rating and open-branch flow audit test.
