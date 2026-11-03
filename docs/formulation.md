# Scheduling formulation and decisions

This formulation schedules all required maintenance jobs on the RTS-GMLC network, with recorded 10/20/30-job examples. It chooses their start weeks, thereby choosing which subset of branches is unavailable each week. The default solve requires every MW of demand to be served at every modeled representative hour. Accepting or deferring maintenance jobs, priority scores, unit commitment and storage are outside this formulation. Additional contingencies are imposed by the optional [preventive N-1 extension](n_minus_one.md).

## Sets and inputs

- Jobs $j\in J$, each on AC branch $\ell(j)$, with duration $p_j$, release week $r_j$, inclusive completion deadline $d_j$, area $a(j)$ and crew demand $b_j$.
- Feasible starts $S_j=\{r_j,\ldots,d_j-p_j+1\}$.
- Ordinal weeks $t=1,\ldots,52$, crew availability $K_{at}$, and explicit conflict pairs $\mathcal C$.
- Buses $n\in N$, AC branches $\ell\in L$, generators $g\in G_n$, and one separately modeled HVDC transfer.
- Actual representative hours $h\in H_t$ with weights $\pi_h$ in hours. Demand is $D_{nh}$, generation availability $\overline G_{gh}$, and generation cost $c_g$ in USD/MWh.
- Branch coefficient $B_\ell=100/(X_\ell\tau_\ell)$ in MW/rad, continuous rating $F_\ell$ in MW and a valid switching bound $M_\ell$ in MW.

The ten-job case has 46 feasible job/start pairs. Its windows cover weeks 5 through 17, so only those 13 weeks and their 39 representative hours affect the optimum. Outside those weeks no job can be active; intact-network cost is constant and is restored during evaluation.

## Variables

- $x_{js}\in\{0,1\}$: job j starts in week s.
- $y_{jt}\in[0,1]$: job j is active in week t. These variables are implied binary by their exact definitions from x.
- $G_{gh}\ge0$: generator output, in MW.
- $f_{\ell h}$: signed AC branch flow, in MW.
- $\theta_{nh}$: bus voltage angle, in radians.
- $q_h$: signed HVDC transfer, in MW.

No load-shedding variable is free in the default model. The implementation retains zero-fixed shedding columns for compatibility with the dispatch oracle. The optional penalized variant frees them between zero and nodal demand and adds VOLL to the objective.

## Objective

Minimize weighted generation cost:

$$\min\ \sum_t\sum_{h\in H_t}\pi_h\sum_g c_g G_{gh}.$$

The implementation subtracts intact-network cost over the active weeks and divides dollars by 1,000 for numerical scaling. These changes do not change the optimal calendar. The fixed baseline offset is retained in the MILP objective so the reported relative MIP gap concerns maintenance-related incremental cost rather than the much larger ordinary system operating cost.

Maintenance labor cost is not in this objective: with every job mandatory, fixed durations and fixed crew demands, a constant per-crew-week labor rate contributes the same total to every feasible calendar. Time-dependent labor costs could be added later.

## Scheduling constraints

Every required job starts exactly once:

$$\sum_{s\in S_j}x_{js}=1\qquad\forall j.$$

Its activity spans consecutive weeks without preemption:

$$y_{jt}=\sum_{\substack{s\in S_j:\ s\le t\lt s+p_j}}x_{js}\qquad\forall j,t.$$

Crew capacity within each area:

$$\sum_{j:a(j)=a} b_jy_{jt}\le K_{at}\qquad\forall a,t.$$

Explicitly excluded job pairs cannot overlap:

$$y_{jt}+y_{kt}\le1\qquad\forall(j,k)\in\mathcal C,\ t.$$

The actual ten-job core case has no explicit conflict pairs. Its concurrency is governed by crew capacities and electrical dispatch. The generic formulation still supports conflicts for other cases. Parallel circuits are not automatically forbidden from overlapping.

Crews are identical within each area. For the constant crew capacities used here, fixed nonpreemptive job intervals can be assigned to individual crews whenever their maximum overlap respects capacity; an individual-worker assignment variable is therefore unnecessary.

## Network constraints

At each bus, generation plus incoming AC/DC flows minus outgoing AC/DC flows equals demand:

$$\sum_{g\in G_n}G_{gh}+\sum_{\ell:r(\ell)=n}f_{\ell h}-\sum_{\ell:o(\ell)=n}f_{\ell h}+\operatorname{DCnet}_{nh}=D_{nh}\qquad\forall n,h.$$

Each generator respects its hourly available output:

$$0\le G_{gh}\le\overline G_{gh}.$$

For permanently available AC branches:

$$f_{\ell h}=B_\ell(\theta_{o(\ell)h}-\theta_{r(\ell)h}),\qquad -F_\ell\le f_{\ell h}\le F_\ell.$$

For the branch maintained by job j:

$$-F_\ell(1-y_{jt(h)})\le f_{\ell h}\le F_\ell(1-y_{jt(h)}),$$

$$-M_\ell y_{jt(h)}\le f_{\ell h}-B_\ell(\theta_{o(\ell)h}-\theta_{r(\ell)h})\le M_\ell y_{jt(h)}.$$

When y=0, the branch has its ordinary flow equation and rating. When y=1, its flow is zero and its ordinary angle equation is relaxed. Merely setting flow to zero while keeping the ordinary angle equation would incorrectly force equal endpoint angles across an open branch.

The lossless controllable HVDC transfer satisfies $-100\le q_h\le100$ and enters the two endpoint balances with opposite signs. It has no AC angle equation. One AC bus angle is fixed at zero per modeled hour.

### Flow redistribution and LODFs

The original planned-topology formulations use no explicit line outage distribution factor (LODF) matrix. The direct model changes branch status and solves the remaining DC equations, while the configuration model solves a fixed-outage DC optimal power flow for each whole outage set. These calculations determine redistribution and generator redispatch directly. The optional preventive N-1 configuration mode now uses topology-specific LODFs for additional failures, with explicit bridge constraints for islanding contingencies; see [N-1 formulation and results](n_minus_one.md).

For a non-islanding single outage k with injections held fixed, an LODF represents the relation `post_flow[l] = pre_flow[l] + LODF[l,k] * pre_flow[k]`. LODFs provide another representation of the DC response. Several simultaneous outages require a suitable multiple-outage formulation or recomputation; simply adding intact-network single-outage impacts does not in general reproduce the changed network. The current topology-based calculations already handle the modeled concurrent outages without that approximation.

Reference: MATPOWER manual, Linear Shift Factors, https://matpower.app/manual/matpower/LinearShiftFactors.html . Random unplanned outage probabilities are outside the deterministic scheduling model.

## Valid angle and big-M bounds

All selected job branches can be removed while leaving a connected permanently available AC subnetwork. On any fixed path, sum $F_\ell/B_\ell$ to bound the magnitude of its endpoint angle difference. Shortest paths through fixed lines give valid bounds for each scheduled branch. Multiply by that branch's B to obtain M. Shortest paths from the reference bus also bound each individual angle.

These bounds remain valid for every allowed planned outage calendar under the stated DC physics. They do not come from angles observed in a single base-case dispatch. An additional N-1 failure can break the fixed paths used to derive them, so the security extension uses the configuration formulation and does not reuse those big-M bounds.

## Exact weekly-configuration reformulation

Because the dispatch has no inter-hour ramps, commitment or storage, each weekly outage set S has an independent optimal weighted dispatch cost:

$$Q_t(S)=\min\sum_{h\in H_t}\pi_h\sum_g c_gG_{gh},$$

subject to the same fixed-outage DC network constraints. For ten jobs it is practical to enumerate the locally possible weekly sets, remove crew/conflict violations, and exclude any electrically infeasible sets. Let $\mathcal F_t$ be the remaining sets and $z_{tS}\ge0$ their selection weights.

Use the same x, y and scheduling constraints, and add:

$$\sum_{S\in\mathcal F_t}z_{tS}=1,\qquad y_{jt}=\sum_{S\in\mathcal F_t:j\in S}z_{tS}.$$

Minimize $\sum_{t,S}[Q_t(S)-Q_t(\varnothing)]z_{tS}$. Once x is binary, y is a zero-one vector. A convex combination of distinct subset incidence vectors can equal that zero-one vector only by assigning all mass to its identical subset. Thus z may remain continuous without changing the integer-feasible schedules or objective values.

This is exact for the representative-hour model. Q prices whole simultaneous-outage sets; it is not the sum of individual-outage coefficients. Enumeration grows exponentially, so this reformulation is suited to small cases and is not claimed to scale to arbitrary 30-job instances.

## Separable comparison

For each feasible job/start pair, use

$$c_{js}=\sum_{t=s}^{s+p_j-1}[Q_t(\{j\})-Q_t(\varnothing)].$$

Minimize $\sum_{j,s}c_{js}x_{js}$ under the same scheduling constraints. This comparison model does not impose joint network constraints. Its calendar must be evaluated afterward in the joint network; it can in general be electrically infeasible even though its individual outages are feasible. The first core comparison happens to be feasible.

All original single-outage representative-hour optima in this core case shed zero load. Their penalized-dispatch optimum values therefore also equal the zero-shedding optimum values and can be reused consistently.

## Solver and verification

Both MILPs use scipy.optimize.milp with sparse matrices and the HiGHS backend. The default is a 120-second limit per solve and a relative optimality-gap target of 1e-6. A time-limited incumbent is not labeled optimal unless the solver establishes the requested gap.

Validate every returned calendar against job windows, durations, crews and conflict pairs. Re-solve fixed-outage dispatch LPs without switching inequalities and compare their weighted costs to the MILP objective. Finally replay both optimized calendars on all 8,736 actual modeled hours. This validates their realized DC feasibility and cost, but does not establish optimality for the full-hour objective.

Additional tests compare both formulations against exhaustive enumeration of a two-job case, compare a fixed ten-job calendar against the independent dispatch oracle, and verify hard-service infeasibility after disabling all generation.

The ordinary dispatch oracle also explicitly audits absolute flow against each AC branch's continuous rating, zero flow on maintained branches, and the separate assumed 100-MW HVDC transfer limit. A flow violation above 1e-5 MW raises an error. Calendar evaluations record maximum AC/DC loading ratios and violations, the largest flow on an open branch, and the most loaded AC branch/hour. These ordinary checks concern the planned network state. The optional `--n-minus-one` mode adds a separate preventive contingency audit, as documented in [N-1 constraints](n_minus_one.md).

SciPy reference: https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.milp.html
