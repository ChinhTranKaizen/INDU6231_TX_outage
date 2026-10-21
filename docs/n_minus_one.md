# Preventive N-1 security

The optional `--n-minus-one` mode adds security constraints to the exact weekly-configuration scheduling model. Every representative hour must serve all demand both in the planned maintenance topology and after the loss of any one additional in-service AC branch in the included contingency set. An optional full-hour replay checks the same requirements on every actual modeled hour. The contingency list includes transmission lines and AC transformers, including branches whose loss creates islands. A branch already under maintenance is not failed a second time.

This implementation uses preventive security: generation output, renewable curtailment and HVDC transfer are chosen before the contingency and remain fixed across all its scenarios. Each scenario has its own AC flows and voltage angles. The model permits no load shedding and uses the same source continuous ratings before and after the contingency. Generator outages and failure of the HVDC link are outside this AC-branch contingency set. These are deterministic feasibility requirements; no failure probabilities or expected contingency costs are used.

## Constraints and implementation

For weekly planned outage set S, let E(S) be the remaining AC branches. Choose the common hourly generation vector G and HVDC transfer q to minimize ordinary generation cost. Let X={B11,C11} be the documented exception set (or the empty set in strict mode). For every contingency k in E(S) excluding X, require a feasible DC network on E(S) excluding k:

$$C_gG_h + C_{dc}q_h - d_h = A_{S,k}^{T} f_h^{S,k},$$

$$f_{\ell h}^{S,k}=B_\ell(\theta_{o(\ell)h}^{S,k}-\theta_{r(\ell)h}^{S,k}),\qquad
|f_{\ell h}^{S,k}|\le F_\ell,\quad \ell\in E(S)\setminus\{k\}.$$

The same bounds on generation and HVDC apply as in the ordinary model. Base-state DC balance and ratings are also required. Removed branches carry zero flow. Each resulting AC island must balance its injections; HVDC enters endpoint injections and does not connect AC voltage angles.

The code imposes an equivalent, smaller representation. For each planned topology S, it recomputes its PTDFs and LODFs. For every non-islanding extra outage k:

$$-F_\ell\le f_{\ell h}^{S}+L_{\ell k}^{S}f_{kh}^{S}\le F_\ell,
\qquad \ell\in E(S)\setminus\{k\}.$$

These are linear inequalities in the base-state flow variables. The LODFs are calculated after all planned outages have been removed; intact-network single-outage impacts are not added together to approximate simultaneous outages. The failed branch's post-contingency flow is zero.

For an included bridge contingency k, the ordinary LODF denominator is singular. The implementation identifies bridges using graph connectivity and instead imposes $f_{kh}^{S}=0$. With common fixed injections, this is necessary and sufficient for the two sides to balance after that bridge is lost: all other base flows still satisfy the separate islands' DC equations and ratings. Every islanding contingency other than the two named exceptions remains included, including new bridges created by maintenance. Already islanded planned topologies are supported by grounding one bus per AC component when forming PTDFs.

Thermal inequalities are generated iteratively: solve the current LP, check all surviving branches against every included additional branch outage, add every violated inequality, and repeat. The process returns only when the complete contingency set passes a 1e-6 MW overload tolerance. This is exact constraint generation, rather than selecting a few critical contingencies in advance. The returned objective minimizes generation cost over the complete preventive security feasible region.

Each weekly coefficient $Q_t^{N-1}(S)$ is the weighted sum of these secure hourly optima. A configuration with an infeasible security LP is unavailable to the scheduling master. The job-start, duration, crew, conflict and configuration-linking constraints remain the same. The objective subtracts the ordinary intact-network operating cost as a fixed reference, so the reported increment includes both preventive security cost and maintenance effects. Secure dispatch costs in fixed weeks outside all maintenance windows are included as a constant; their security constraints are checked too.

The direct big-M MILP remains the original planned-topology model. N-1 is implemented in the configuration formulation; original big-M angle bounds must not be reused without checking their validity after an additional branch loss.

Reference for PTDF/LODF definitions: [MATPOWER, Linear Shift Factors](https://matpower.app/manual/matpower/LinearShiftFactors.html).

## Explicit project-scope exceptions: B11 and C11

At the project owner's request, B11 and C11 are excluded from the additional N-1 contingency set by default. Their failures isolate buses 207 and 307 respectively. Each bus has two 55-MW generators (110 MW total), while modeled demand reaches 125 MW; zero-shedding security for those failures is impossible at those hours.

This is a study-scope exception, not a claim of full all-branch N-1 security. The source network, generation capacities, demands and line ratings are unchanged. B11 and C11 remain in the normal network and must respect their line limits under every included contingency. They remain eligible to be selected as planned maintenance jobs; if maintained, their removal must satisfy ordinary zero-shedding dispatch and all other included security constraints. An exception never makes a planned outage automatically feasible.

The default intact-network contingency set has 118 branches. Branches already maintained are also removed from that set. Other branches that become bridges after maintenance are still checked; the code does not exclude all islanding contingencies. Every new audit and solver report lists its exception policy. Use `--strict-contingencies` to restore the original 120-branch set and reproduce its baseline failures.

The new restricted-set baseline audit passes all 156 representative hours. The full-hour audit passes 8,716 of 8,736 actual hours and finds **20 remaining infeasible hours**, saved separately in `results/n_minus_one_exceptions/`. The two approved exceptions therefore remove the original radial-bus obstruction but do not establish full-year baseline security.

Independent fixed-outage dispatch checks identify B12-1 and B13-2 as individually infeasible contingencies at all 20 remaining hours, even with unrestricted post-contingency redispatch. These are separate single failures, not simultaneous failures. Buses 207 and 208 form a useful capacity-cut certificate: their combined demand reaches 296 MW, local generation totals 110 MW, and losing either of those two incoming branches leaves at most 175 MW of import capacity. The resulting shortfall reaches 11 MW. All 20 hours have positive certificates in [the diagnostic report](../results/n_minus_one_exceptions/remaining_failure_diagnostics.json). Additional branch removals cannot increase this cut's generation or import capacity, so rescheduling maintenance cannot repair this obstruction under the full-hour requirement. These additional contingencies remain included.

The legacy 10-job configuration model was re-solved under the approved policy and is optimal for its representative-hour model (460 available weekly configurations, 126 excluded, 0% MIP gap). Its 156-hour replay serves all load and checks all included contingencies, with post-contingency overload below 1e-9 MW. This is not a full-hour feasible calendar: the remaining baseline failures occur outside its maintenance windows. Results are in `results/n_minus_one_exceptions/core10/`. The [completed daily geometric workload sweep](feasibility_sweep_results.md) sampled 66,000 workloads and certified every one infeasible using a schedule-independent full-hour capacity cut; it performed zero full daily network scheduling MILP solves. The [2026-10-21 reproduction](feasibility_sweep_reproduction.md) confirms these results. The representative-hour optimum does not imply full-year feasibility.

## Historical results with the strict 120-branch contingency set

**The originally tested 10/20/30-job annual cases are infeasible when B11/C11 are included under the strict N-1 requirements.** This is a baseline supply limitation, independently of the maintenance calendar. In each case, weeks with no possible maintenance include representative hours where the intact network cannot survive a branch failure. The solver therefore proves infeasibility before enumerating active-week configurations; no optimized secure calendar is reported.

| Mandatory jobs | Fixed weeks with failing representative hours | SciPy MILP status |
|---:|---|---|
| 10 | 29, 30, 33 | 2: infeasible |
| 20 | 29, 30, 33 | 2: infeasible |
| 30 | 30, 33 | 2: infeasible |

The intact-network security audit found 3 infeasible representative hours out of 156. The independent full-year audit found **172 infeasible hours out of 8,736**, with 8,564 feasible. Every failing hour has an island supply-capacity witness involving B11, C11 or both. On feasible hours the maximum audited post-contingency overload was below 1e-9 MW. A new preventive dispatch is optimized for each actual hour; this audit establishes hourly DC security feasibility, not full-hour schedule optimality.

| Representative hour | Source-local timestamp | Failed branch | Isolated bus | Demand MW | Available generation MW | Supply deficit MW |
|---:|---|---|---|---:|---:|---:|
| 4866 | 2020-07-21 18:00 | B11 | 207 | 110.4793 | 110 | 0.4793 |
| 4985 | 2020-07-26 17:00 | B11 | 207 | 117.4052 | 110 | 7.4052 |
| 5414 | 2020-08-13 14:00 | B11 | 207 | 111.1089 | 110 | 1.1089 |
| 5414 | 2020-08-13 14:00 | C11 | 307 | 122.6273 | 110 | 12.6273 |

There is no HVDC import into either isolated bus. Across all actual hours, each isolated bus reaches a maximum 15 MW supply shortfall. Even unrestricted post-contingency generator redispatch cannot supply demand above the island's total available capacity. Higher emergency line ratings cannot resolve a severed connection either.

This does not invalidate the earlier planned-topology results: those solved a less restrictive problem. It shows why a baseline security audit is needed before interpreting a secure maintenance calendar. The findings concern the project's simplified dispatch inputs and source profiles, not a claim about a real power system.

A feasible strict-security study would require an explicitly documented data or resource change, such as sufficient local backup supply or another connection. Allowing emergency load shedding would define a different reliability requirement. Restricting the contingency list would also need an explicit scope justification. The approved B11/C11 scope exceptions are now the default; the original strict results remain historical evidence and must not be interpreted as results under the new policy.

## Reproduce and inspect

After `fetch`, `prepare` and `suite`, check the current policy (the full-hour audit reports the remaining 20 failures):

```bash
python -m rts_maintenance audit-security
python -m rts_maintenance audit-security --full-hours \
  --output results/n_minus_one_exceptions/baseline_full_hour_audit.json
python -m rts_maintenance optimize-configurations --n-minus-one
```

The default security optimization writes to `results/n_minus_one_exceptions/core10`, separately from the strict historical run. To reproduce the strict runs below:

```bash
python -m rts_maintenance audit-security --strict-contingencies
python -m rts_maintenance audit-security --strict-contingencies --full-hours \
  --output results/n_minus_one/baseline_full_hour_audit.json
python -m rts_maintenance optimize-configurations --n-minus-one --strict-contingencies \
  --instance data/instances/s42_j10_k2_narrow \
  --output results/n_minus_one/core10
python -m rts_maintenance optimize-configurations --n-minus-one --strict-contingencies \
  --instance data/instances/s42_j20_k2_narrow \
  --output results/n_minus_one/core20
python -m rts_maintenance optimize-configurations --n-minus-one --strict-contingencies \
  --instance data/instances/s42_j30_k2_narrow \
  --output results/n_minus_one/core30
python -m unittest discover -s tests -v
```

The configuration formulation does not require separable screening coefficients. The MILP time limit excludes preprocessing and replay. `--n-minus-one --allow-shedding` is rejected to preserve the stated hard-service requirement.

Results: [representative baseline audit](../results/n_minus_one/baseline_audit.json), [full-hour baseline audit with capacity witnesses](../results/n_minus_one/baseline_full_hour_audit.json), and [10/20/30-job summary](../results/n_minus_one/benchmark.json). Earlier result folders retain their original planned-topology meaning.

Tests cover an analytically solvable secure-dispatch example, independent post-contingency DC replay with fixed injections, islanding and already-islanded topologies, LODF recomputation after maintenance, an insufficient-supply certificate, a small secure scheduling optimum checked against exhaustive calendar enumeration, fixed-week security costs, and annual scheduling infeasibility.
