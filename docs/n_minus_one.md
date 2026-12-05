# Preventive N-1 security

`--n-minus-one` adds AC-branch N-1 to the weekly-configuration model. In every representative hour, one dispatch must serve all load on the planned topology and after the loss of any one additional in-service AC branch outside the exception set. `--full-hours` replays the same check on all 8,736 hours. Generation, curtailment and HVDC stay fixed across contingencies, while flows and angles change. Ratings stay at continuous values before and after the outage, except in the LTE sweep ([feasibility_sweep.md](feasibility_sweep.md)). The contingency set excludes generator and HVDC failures.

## Model

For planned outage set S with remaining branches E(S) and exception set X, every contingency k in E(S) \ X must leave a feasible DC network:

$$C_gG_h + C_{dc}q_h - d_h = A_{S,k}^{T} f_h^{S,k},\qquad f_{\ell h}^{S,k}=B_\ell(\theta_{o(\ell)h}^{S,k}-\theta_{r(\ell)h}^{S,k}),\qquad |f_{\ell h}^{S,k}|\le F_\ell.$$

The code recomputes PTDFs and LODFs for each planned topology and imposes

$$-F_\ell\le f_{\ell h}^{S}+L_{\ell k}^{S}f_{kh}^{S}\le F_\ell,\qquad \ell\in E(S)\setminus\{k\}.$$

- **Bridges.** When k islands the network, the LODF is singular. The code finds bridges by graph connectivity and imposes $f_{kh}^{S}=0$, which is necessary and sufficient for both islands to balance under fixed injections. It grounds one bus per component for topologies that maintenance has already split.
- **Constraint generation.** The code solves the LP, checks every surviving branch under every included contingency, adds all violated rows and repeats until no overload exceeds 1e-6 MW. The result is the exact preventive optimum.
- **Scheduling.** $Q_t^{N-1}(S)$ replaces $Q_t(S)$. Configurations with an infeasible security LP drop out. The objective subtracts the ordinary intact cost, so the increment includes the cost of security. The direct big-M model has no N-1 mode, because an extra failure can break the paths its big-M bounds rely on. `--n-minus-one --allow-shedding` is rejected.

Reference: [MATPOWER, Linear Shift Factors](https://matpower.app/manual/matpower/LinearShiftFactors.html).

## Current policy: four exceptions (approved 2026-11-03)

`CONTINGENCY_EXCEPTION_REASONS` in `rts_maintenance/security.py` holds one reason per branch. Every audit, solver report and sweep certificate writes the list with its reasons.

| Branch | Connects | Reason | Baseline hours that fail without it |
|---|---|---|---:|
| B11 | 207-208 | Sole AC link to bus 207. Losing it strands two 55 MW CTs (110 MW) with up to 125 MW of load. | 162 |
| C11 | 307-308 | Sole AC link to bus 307, with the same shortfall. | 39 |
| B12-1 | 208-209 | One of two 175 MW lines into the 207/208 pocket. Losing it leaves 175 MW import + 110 MW of CTs against up to 296 MW of demand. | 20 |
| B13-2 | 208-210 | The other pocket line, with the same shortfall. | 20 |

B11 and C11 share 29 failing hours (172 distinct). The 20 pocket hours fall on summer afternoons between 18 July and 26 August, and all of them are among the 172. The exceptions apply only to *additional* failures. All four branches keep their ratings and stay eligible for maintenance. Planning B12-1 or B13-2 out remains infeasible in those 20 hours, because the remaining 175 MW line cannot carry the 186 MW the pocket must import.

Consequences, from `results/n_minus_one_pocket_exceptions/`:

- The baseline passes 116 contingencies in 156/156 representative and 8,736/8,736 actual hours (max overload 1.6e-12 MW).
- The 10-job secure calendar matches the B11/C11 one (460 configurations, 126 excluded). Its full-hour replay serves all load across 1,009,848 hour-contingency checks. No earlier policy produced a full-year secure calendar.
- The representative objective falls by $1,113,504 to $25,334,107. The full-hour increment is $29,974,989, against $89,712 for the ordinary calendar, so preventive dispatch accounts for nearly all of the secure cost.
- Four branches have no N-1 protection. One failure sheds up to 15 MW at bus 207 (162 h), 15 MW at bus 307 (39 h), or 11 MW across 207/208 (20 h). Read every secure result as N-1 on 116 of 120 branches.
- The B11/C11 [feasibility sweep](feasibility_sweep.md) certificate no longer holds, because the pocket's secure import rises from 175 to 350 MW. The daily Benders classifier reran the 66,000 workloads under this policy: 18.9% feasible, 41 unresolved.

## Earlier policies

**Strict, 120 branches (to 2026-10-19).** The full-hour audit fails 172 of 8,736 hours, each with an island-supply witness on B11 or C11 (`results/n_minus_one/`). The 10-, 20- and 30-job MILPs are infeasible before any maintenance choice, because the failing representative hours fall in weeks without maintenance (29, 30, 33).

| Hour | Time | Failed | Island bus | Demand MW | Supply MW |
|---:|---|---|---|---:|---:|
| 4866 | 2020-07-21 18:00 | B11 | 207 | 110.48 | 110 |
| 4985 | 2020-07-26 17:00 | B11 | 207 | 117.41 | 110 |
| 5414 | 2020-08-13 14:00 | B11 | 207 | 111.11 | 110 |
| 5414 | 2020-08-13 14:00 | C11 | 307 | 122.63 | 110 |

**B11 and C11 excepted (2026-10-19 to 2026-11-03).** With 118 contingencies, every representative hour passes, while 20 actual hours fail on B12-1 or B13-2 (`results/n_minus_one_exceptions/`). The 207/208 cut certifies each failure: 296 MW of demand > 110 MW local + 175 MW import, and no maintenance choice can raise either term. The 10-job secure calendar is optimal on representative hours but is not full-hour feasible, because the 20 failing hours lie outside its maintenance weeks. The 66,000-workload sweep ran under this policy.

## Reproduce

```bash
python -m rts_maintenance audit-security [--full-hours]
python -m rts_maintenance optimize-configurations --n-minus-one --full-hours
# Earlier policies:
python -m rts_maintenance audit-security --full-hours --strict-contingencies
python -m rts_maintenance audit-security --full-hours --contingency-exceptions B11 C11 \
  --output results/n_minus_one_exceptions/baseline_full_hour_audit.json
```
