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

## Current policy: four contingency exceptions (approved 2026-11-03)

On 2026-11-03 the project owner approved excluding B12-1 and B13-2 from the additional contingency set, alongside B11 and C11. `CONTINGENCY_EXCEPTION_REASONS` in `rts_maintenance/security.py` holds the reason for each branch. Every audit, solver report and sweep certificate writes the exception list together with those reasons.

| Branch | Connects | Reason | Baseline hours that fail without it |
|---|---|---|---:|
| B11 | 207 to 208 | Sole AC link to bus 207. Its loss islands two 55 MW CTs (110 MW) with up to 125 MW of load. | 162 |
| C11 | 307 to 308 | Sole AC link to bus 307. Its loss islands two 55 MW CTs (110 MW) with up to 125 MW of load. | 39 |
| B12-1 | 208 to 209 | One of two 175 MW lines into the 207/208 pocket. Its loss leaves 175 MW of import plus 110 MW of local CTs against up to 296 MW of demand. | 20 |
| B13-2 | 208 to 210 | The other 175 MW line into the 207/208 pocket, with the same shortfall. | 20 |

The B11 and C11 counts come from the strict 120-branch audit and overlap in 29 hours (172 distinct hours). The 20 pocket hours fall between 2020-07-18 and 2020-08-26, 13:00 to 17:00, and form a subset of those 172.

All four branches keep their normal ratings, stay in the maintenance sampling population, and must pass ordinary dispatch and every included contingency when planned out. A planned outage of B12-1 or B13-2 remains infeasible in the same 20 peak hours, because one 175 MW line cannot carry the 186 MW the pocket must import.

### Consequences

- **Baseline security passes in every hour.** The audit checks 116 contingencies per hour and passes 156 of 156 representative hours and 8,736 of 8,736 actual hours. The largest post-contingency overload is 1.6e-12 MW. See `results/n_minus_one_pocket_exceptions/`.
- **The 10-job secure calendar now holds for the full year.** The solver returns the same calendar as under the B11/C11 policy (460 weekly configurations available, 126 excluded). Its full-hour replay serves all load and passes 1,009,848 hour-contingency checks, with overload below 4e-12 MW. No earlier policy produced a full-hour secure calendar.
- **Security dispatch costs less but stays large.** The representative-hour objective falls by $1,113,504, from $26,447,611 to $25,334,107, because dispatch no longer reserves import headroom for the pocket. The full-hour increment over the ordinary intact network is $29,974,989. The ordinary network-coupled calendar's increment is $89,712, so preventive security dispatch accounts for nearly all of the secure figure.
- **Four branches carry no N-1 protection.** In this model a single failure of an excepted branch sheds up to 15 MW at bus 207 (162 hours), up to 15 MW at bus 307 (39 hours), or up to 11 MW across 207/208 (20 hours). Read every secure result as N-1 on 116 of 120 AC branches.
- **The 66,000-workload sweep no longer applies to the default policy.** The secure import bound for the 207/208 cut rises from 175 MW to 350 MW, so the universal certificate disappears. The sweep runner refuses `configs/feasibility_study.json` and stops with "certificate unavailable". Classifying workloads under four exceptions needs a daily network MILP, which this repository does not implement. The completed sweep remains valid under its own policy, recorded in `configs/feasibility_study_b11_c11.json`. That file matches the published run's `config_sha256_at_run`. The 2,106 duration/window failures stay infeasible under any contingency policy.

## Earlier policy: B11 and C11 exceptions

At the project owner's request, B11 and C11 were excluded from the additional N-1 contingency set from 2026-10-19 until 2026-11-03. The text below records that policy and its results in `results/n_minus_one_exceptions/`. Their failures isolate buses 207 and 307 respectively. Each bus has two 55-MW generators (110 MW total), while modeled demand reaches 125 MW; zero-shedding security for those failures is impossible at those hours.

This is a study-scope exception, not a claim of full all-branch N-1 security. The source network, generation capacities, demands and line ratings are unchanged. B11 and C11 remain in the normal network and must respect their line limits under every included contingency. They remain eligible to be selected as planned maintenance jobs; if maintained, their removal must satisfy ordinary zero-shedding dispatch and all other included security constraints. An exception never makes a planned outage automatically feasible.

Under that policy the intact-network contingency set had 118 branches. Branches already maintained are also removed from that set. Other branches that become bridges after maintenance are still checked; the code does not exclude all islanding contingencies. Every new audit and solver report lists its exception policy. Use `--strict-contingencies` to restore the original 120-branch set and reproduce its baseline failures.

The new restricted-set baseline audit passes all 156 representative hours. The full-hour audit passes 8,716 of 8,736 actual hours and finds **20 remaining infeasible hours**, saved separately in `results/n_minus_one_exceptions/`. The two approved exceptions therefore remove the original radial-bus obstruction but do not establish full-year baseline security.

Independent fixed-outage dispatch checks identify B12-1 and B13-2 as individually infeasible contingencies at all 20 remaining hours, even with unrestricted post-contingency redispatch. These are separate single failures, not simultaneous failures. Buses 207 and 208 form a useful capacity-cut certificate: their combined demand reaches 296 MW, local generation totals 110 MW, and losing either of those two incoming branches leaves at most 175 MW of import capacity. The resulting shortfall reaches 11 MW. All 20 hours have positive certificates in [the diagnostic report](../results/n_minus_one_exceptions/remaining_failure_diagnostics.json). Additional branch removals cannot increase this cut's generation or import capacity, so rescheduling maintenance cannot repair this obstruction under the full-hour requirement. These additional contingencies remain included.

The legacy 10-job configuration model was re-solved under the approved policy and is optimal for its representative-hour model (460 available weekly configurations, 126 excluded, 0% MIP gap). Its 156-hour replay serves all load and checks all included contingencies, with post-contingency overload below 1e-9 MW. This is not a full-hour feasible calendar: the remaining baseline failures occur outside its maintenance windows. Results are in `results/n_minus_one_exceptions/core10/`. The revised daily geometric sweep has now generated all 66,000 workloads and classified every one as infeasible using a validated, schedule-independent capacity-cut certificate. It did not solve full daily scheduling MILPs and does not inherit a full-year feasibility claim from the representative-hour result. See [the sweep results](feasibility_sweep_results.md).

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

A feasible strict-security study would require an explicitly documented data or resource change, such as sufficient local backup supply or another connection. Allowing emergency load shedding would define a different reliability requirement. Restricting the contingency list would also need an explicit scope justification. The four-branch exception policy is now the default; the B11/C11 and original strict results remain historical evidence and must not be interpreted as results under the new policy.

## Reproduce and inspect

After `fetch`, `prepare` and `suite`, check the current four-exception policy (every hour passes):

```bash
python -m rts_maintenance audit-security
python -m rts_maintenance audit-security --full-hours \
  --output results/n_minus_one_pocket_exceptions/baseline_full_hour_audit.json
python -m rts_maintenance optimize-configurations --n-minus-one --full-hours
```

The default security optimization writes to `results/n_minus_one_pocket_exceptions/core10`. Reproduce the earlier B11/C11 policy with an explicit list and output (the full-hour audit reports its 20 failures):

```bash
python -m rts_maintenance audit-security --contingency-exceptions B11 C11 \
  --output results/n_minus_one_exceptions/baseline_audit.json
python -m rts_maintenance audit-security --contingency-exceptions B11 C11 --full-hours \
  --output results/n_minus_one_exceptions/baseline_full_hour_audit.json
python -m rts_maintenance optimize-configurations --n-minus-one --contingency-exceptions B11 C11 \
  --output results/n_minus_one_exceptions/core10
```

To reproduce the strict runs below:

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
