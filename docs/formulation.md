# Scheduling formulation

The model picks a start week for every mandatory job, which fixes the set of branches out of service each week, and minimizes weighted dispatch cost with zero shedding. It leaves out job deferral, unit commitment and storage. [n_minus_one.md](n_minus_one.md) adds contingencies.

## Inputs and variables

- Jobs $j$ on branch $\ell(j)$ with duration $p_j$, release $r_j$, inclusive deadline $d_j$, area $a(j)$ and crew demand $b_j$. Starts $S_j=\{r_j,\ldots,d_j-p_j+1\}$.
- Weeks $t=1..52$, crews $K_{at}$, conflict pairs $\mathcal C$.
- Representative hours $h\in H_t$ with weight $\pi_h$, demand $D_{nh}$, availability $\overline G_{gh}$, cost $c_g$.
- Branch $B_\ell=100/(X_\ell\tau_\ell)$ MW/rad, rating $F_\ell$, big-M $M_\ell$ ([data.md](data.md)).
- $x_{js}\in\{0,1\}$ start, $y_{jt}\in[0,1]$ activity (binary by definition), $G_{gh}\ge0$, flows $f_{\ell h}$, angles $\theta_{nh}$, HVDC $q_h\in[-100,100]$.

## Direct MILP (`optimize`)

**Objective.** Minimize generation cost, weighted by the hours each representative hour stands for.

$$\min\ \sum_t\sum_{h\in H_t}\pi_h\sum_g c_g G_{gh}$$

**(S1) One start.** Each job starts exactly once, inside its window.

$$\sum_{s\in S_j}x_{js}=1\qquad\forall j$$

**(S2) Activity.** Job j is active in week t when it started within the previous $p_j$ weeks, so it runs without a break.

$$y_{jt}=\sum_{s\in S_j:\ s\le t\lt s+p_j}x_{js}\qquad\forall j,t$$

**(S3) Crews.** Active jobs in an area never use more crews than the area has that week.

$$\sum_{j:a(j)=a} b_jy_{jt}\le K_{at}\qquad\forall a,t$$

**(S4) Conflicts.** Two jobs in a conflict pair are never active in the same week.

$$y_{jt}+y_{kt}\le1\qquad\forall (j,k)\in\mathcal C,\ t$$

The network rows apply in every representative hour h, where t(h) is its week.

**(N1) Nodal balance.** At each bus, generation plus net AC and HVDC inflow equals demand. Shedding is fixed at zero.

$$\sum_{g\in G_n}G_{gh}+\sum_{\ell:r(\ell)=n}f_{\ell h}-\sum_{\ell:o(\ell)=n}f_{\ell h}+\mathrm{DCnet}_{nh}=D_{nh}\qquad\forall n,h$$

**(N2) Generation.** Each unit produces between zero and its availability in that hour.

$$0\le G_{gh}\le\overline G_{gh}\qquad\forall g,h$$

**(N3) Fixed branches.** A branch that no job maintains follows the DC flow law and its rating.

$$f_{\ell h}=B_\ell(\theta_{o(\ell)h}-\theta_{r(\ell)h}),\qquad |f_{\ell h}|\le F_\ell$$

**(N4) Maintained branch, flow.** In service ($y=0$), the flow respects the rating. Out of service ($y=1$), the flow is zero.

$$|f_{\ell h}|\le F_\ell(1-y_{jt(h)})$$

**(N5) Maintained branch, angles.** In service, the DC flow law holds. Out of service, the big-M relaxes it so the endpoint angles can differ. If the angle row stayed active while the flow was zero, it would force equal angles across an open branch.

$$|f_{\ell h}-B_\ell(\theta_{o(\ell)h}-\theta_{r(\ell)h})|\le M_\ell y_{jt(h)}$$

**(N6) HVDC and reference.** The HVDC transfer stays within $\pm100$ MW and has no angle equation. One bus angle is fixed at zero in each hour.

The code subtracts the intact-network cost and works in thousands of USD, so the MIP gap measures the maintenance increment. Labor cost drops out, because every job is mandatory with a fixed duration and crew. In the core case only weeks 5-17 (39 representative hours) carry decisions.

## Exact weekly configurations (`optimize-configurations`)

Dispatch has no inter-hour coupling, so each weekly outage set S has its own cost $Q_t(S)$: the weighted optimum of a fixed-outage DC OPF with (N1)-(N6). The code enumerates the sets that crews and conflicts allow, prices each with LPs, and drops the electrically infeasible ones. The sets that remain form $\mathcal F_t$. The model keeps (S1)-(S4), replaces the network rows with $z_{tS}\ge0$, and adds:

**Objective.** Minimize the incremental cost of the outage set chosen in each week.

$$\min\sum_{t,S}[Q_t(S)-Q_t(\varnothing)]z_{tS}$$

**(C1) One configuration per week.** The weights on week t's feasible outage sets sum to one.

$$\sum_{S\in\mathcal F_t}z_{tS}=1\qquad\forall t$$

**(C2) Linking.** Job j is active in week t exactly when the chosen set contains its branch. This ties the schedule to the priced configuration.

$$y_{jt}=\sum_{S\in\mathcal F_t:\ j\in S}z_{tS}\qquad\forall j,t$$

With x binary, y is a 0/1 vector that only its own subset can reproduce, so z can stay continuous. The reformulation is exact for the representative model. Enumeration grows exponentially with the number of jobs eligible in a week.

## Separable comparison

**Start cost.** Starting job j in week s costs the sum of its single-outage weekly increments over every week the job occupies. Each increment comes from pricing the branch out on its own against the intact network.

$$c_{js}=\sum_{t=s}^{s+p_j-1}[Q_t(\{j\})-Q_t(\varnothing)]$$

**Objective.** Minimize the total start cost.

$$\min\sum_{j,s}c_{js}x_{js}$$

**Constraints.** Only (S1)-(S4). The model has no network rows, so it never sees two outages interact. The joint network then prices its calendar. In general that calendar can be infeasible there. In the core case it is not.

## Solver and checks

`scipy.optimize.milp` (HiGHS), with a 120 s limit per solve and a 1e-6 relative gap. Each returned calendar gets a window/crew/conflict check, a re-solve of fixed-outage LPs, and a replay on all 8,736 hours with flow audits. Any AC, HVDC or open-branch violation above 1e-5 MW raises an error. The replay proves feasibility and realized cost. It does not prove full-hour optimality.
