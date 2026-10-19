# Data design and assumptions

## Data origin

Network parameters, generators, regional load, and renewable/hydro profiles come from [GridMod/RTS-GMLC](https://github.com/GridMod/RTS-GMLC), a synthetic test system developed by DOE/NREL/ALLIANCE. All downloaded files are pinned to the revision and SHA-256 hashes in `configs/source_lock.json`. The complete upstream README and its data-use notice are retained in `THIRD_PARTY_RTS_GMLC_NOTICE.md` and copied with processed data.

The reference is C. Barrows et al., “The IEEE Reliability Test System: A Proposed 2019 Update,” IEEE Transactions on Power Systems, 35(1), 119–127, 2020.

## Time and demand

Use the first 364 days of 2020: January 1 through December 29. These form 52 ordinal weeks of seven days, not ISO calendar weeks. December 30–31 (48 hours) are deliberately excluded. Original timestamps are source-local naive values; no timezone or DST conversion is applied. Source Period 1 denotes the interval starting at 00:00, and Period 24 starts at 23:00.

Regional demand is allocated to buses in proportion to their source nominal MW loads within the area. Each area's nodal demand is checked against the hourly regional total. No load or generation observations are shuffled across dates or areas.

## Dispatch simplifications

- Lossless DC power flow, on a 100-MVA base, with radians for bus angles. Each AC branch uses `100 / (X * tap)` MW/rad; source tap 0 means 1. Continuous flow ratings are used. Source charging susceptance is not the DC series coefficient.
- The HVDC link is a separate bidirectional, lossless controllable transfer with an explicitly assumed 100-MW capacity. The source `MW Load` field is a setpoint, not a validated capacity rating. HVDC has no AC angle equation and no maintenance job in the core cases.
- Thermal plants have constant capacity, zero minimum output, no startup/no-load decisions, no ramps, no reserves, and no forced outages. The linear fuel-cost slope is the full-load total heat divided by full-load output, plus VOM. Source heat rates in BTU/kWh are divided by 1,000 before multiplying by fuel price in dollars/MMBTU. This preserves full-load fuel cost while approximating part-load cost with a line through the origin.
- Wind, PV and rooftop PV use actual day-ahead forecast availability, bounded by nameplate. All are curtailable, including rooftop PV; that is an explicit simplification relative to conventional treatment of rooftop PV.
- Hydro and run-of-river output profiles become hourly upper bounds. Hydro energy budgets, water opportunity costs, and intertemporal constraints are omitted.
- CSP inflow is used as direct available generation, capped at the plant's nameplate. Thermal storage and energy shifting are omitted. CSP has source VOM cost.
- The battery and three synchronous condensers remain in the 158-record index but have zero active-power availability. This prevents battery output from appearing without an energy balance.
- Profile values above nameplate are capped and reported in `availability_clipping.csv`; negative or nonfinite availability is rejected.
- Load shedding at each bus is bounded between zero and its demand and penalized at an assumed $10,000/MWh. Costs are USD. No N-1 security guarantee is made.

These choices intentionally define a tractable baseline. They do not reproduce a full RTS-GMLC unit-commitment study or the preliminary dollar figures in the original proposal.

## Representative hours

For each week, rank actual hours by total demand minus available wind, PV, rooftop PV and direct CSP. Select the minimum, lower median and maximum net-load observations, retaining the complete spatial demand/availability vectors at each selected timestamp.

Assign each of the 168 actual hours to the selected hour with the closest total net load. The number of assignments is that representative's weight in hours. Ties are deterministic, and each representative owns its own hour, so all weights are positive and sum to 168. This does not guarantee preservation of spatial congestion. Full-hour validation remains necessary.

## Synthetic job construction

Selection uses topology, never dispatch costs. Each seed builds a 30-job parent roster. Smaller cases use its 10- or 20-job prefix, preserving job identities, durations and narrow windows. The early jobs include one parallel-circuit pair per area, transformers, and inter-area ties. Other jobs are selected with randomized ordering and area balancing. Inter-area jobs use one of their endpoint areas, preferring the less loaded area when selected.

Every selection preserves connectivity after removing all selected branches. Thus a permanent connected AC subnetwork exists under every core schedule. Bridge outages and outage-induced islanding are intentionally outside the core dataset. This restriction makes a valid angle-bound construction straightforward but limits generalization to islanding scenarios.

Transformers take three weeks. Other branches take one or two weeks, sampled from `[1,2,2]`. These are experimental durations, not inferred asset maintenance requirements. One crew is required continuously for the duration; jobs are nonpreemptive and have no travel or setup time.

Construct a sequential one-crew calendar for each area, starting from a common seeded season anchor. Add independently sampled 1–3 weeks of slack before and after each job for narrow windows. Wide windows add eight more weeks on both sides, clipped to the horizon. A deadline is the inclusive last week in which a job may be active. Valid starts are `release ... deadline - duration + 1`.

This constructive sampler conditions the experiment on scheduling feasibility and clusters maintenance in a common season. It does not represent a statistical model of real maintenance requests. An independent random-window or deliberately infeasible instance family can be added later.

Synthetic work-access conflicts select up to three pairs of jobs sharing a bus whose reference intervals do not overlap. The conflicts are assumed work policies, not electrical safety facts inferred from the topology. Protected parallel-circuit candidate pairs are not directly excluded. Some small cases have no work-access conflicts.

Each parallel pair's overlap flag is certified by finding a complete feasible calendar with that pair overlapping while other jobs retain reference starts. A one-crew same-area case necessarily disallows overlap. A failed construction is not a proof that overlap is impossible in every other calendar.

## Valid big-M values

For a fixed active branch, the flow limit implies `|theta_o - theta_r| <= F/B`. Sum these bounds along a path of permanently available branches. The shortest such path gives a valid bound on the angle difference between the endpoints of a scheduled branch, for every allowed outage combination. Multiply by that scheduled branch's B to obtain its big-M in MW, with a small numerical margin.

This construction does not use angles observed in one base-case dispatch. It relies on the connected fixed subnetwork and the exact modeled DC equations; changing taps, ratings, candidate jobs, or network physics requires regeneration.

## Costs for the separable benchmark

Let Q_t(S) be the weighted dispatch-plus-shedding cost of week t with outage set S. First compute `delta[j,t] = Q_t({j}) - Q_t(empty)`. A job starting at s has coefficient `sum(delta[j,t] for t=s,...,s+p[j]-1)`. Keep negative increments. Do not use only the first week's cost, or only one peak-hour cost, for a multiweek job.

The screen command uses precisely the same hourly vectors, representative weights and dispatch assumptions intended for the coupled model. Pair interactions are `Q_h({j,k}) - Q_h({j}) - Q_h({k}) + Q_h(empty)`, in dollars per hour. Pair screening evaluates the pair-only electrical state, not the cost of a complete calendar.

## Experimental controls and next work

Use paired comparisons within a seed. Changing crew counts leaves jobs and windows unchanged. Changing width leaves identities, durations, crew assignments and exclusions unchanged; wide windows contain narrow windows. Across job counts, compare nested prefixes. Across seeds, compare independent synthetic constructions.

The reference calendar is a feasibility certificate, not an optimal schedule or a heuristic comparator. The scheduling implementations and first consistently evaluated comparison are documented in formulation.md and optimization_results.md. They report costs above the intact-network baseline, MWh shed, runtime, incumbent, bound and termination status, and evaluate final calendars on every one of the 8,736 modeled hours. Those first results concern one instance and do not establish a general benefit across the whole synthetic suite.

The dispatch oracle and original screening permit penalized shedding by default. The subsequent scheduling optimizers require zero shedding by default and support penalized shedding only as an explicit option. In the core instance, every screened single-outage optimum sheds zero load, so the screened individual-outage costs also equal the hard-service optima at the same representative hours.
