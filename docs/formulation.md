# Scheduling formulation

The weekly models pick a start week for every mandatory job, which fixes the set of branches out of service each week, and minimize weighted dispatch cost with zero shedding. They leave out job deferral, unit commitment and storage. The daily model answers a different question: does any calendar exist that meets windows, crews and preventive N-1 in all 8,736 hours? [n_minus_one.md](n_minus_one.md) details the contingency model and [feasibility_sweep.md](feasibility_sweep.md) the daily study.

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

**(N6) HVDC and reference.** The HVDC transfer stays within $\pm100$ MW and has no angle equation. Bus index 0 holds angle zero in each hour.

$$-100\le q_h\le100,\qquad \theta_{0h}=0$$

**(N7) Angle bounds.** Each bus angle stays within the path bound from the reference. $\delta_n$ is the shortest path from bus 0 to bus n, with each never-maintained branch weighted $F_\ell/B_\ell$. Each such branch caps its own angle difference at $F_\ell/B_\ell$, so every feasible dispatch satisfies the bound. The bound cuts no feasible point and tightens the LP relaxation. The code (`angle_bounds`) multiplies $\delta_n$ by $1+10^{-9}$.

$$|\theta_{nh}|\le\delta_n\qquad\forall n,h$$

**Big-M.** $M_\ell=B_\ell\cdot\mathrm{dist}(o(\ell),r(\ell))\cdot(1+10^{-9})$, with the same path weights. Both N5 and N7 need the never-maintained network to stay connected, and the code raises an error otherwise. The model therefore cannot handle workloads whose outages can split the fixed network, such as the random daily draws.

The code subtracts the intact-network cost through a variable fixed at one. It works in thousands of USD, so the MIP gap measures the maintenance increment. Labor cost drops out, because every job is mandatory with a fixed duration and crew. In the core case only weeks 5-17 (39 representative hours) carry decisions. The objective covers only weeks inside some job's window, because the remaining weeks add a constant.

**Shedding variant.** `--allow-shedding` raises the shed upper bound from zero to $D_{nh}$ and adds $\$10{,}000/\text{MWh}$ times shed to the objective. The default forbids it.

## Exact weekly configurations (`optimize-configurations`)

Dispatch has no inter-hour coupling, so each weekly outage set S has its own cost $Q_t(S)$: the weighted optimum of a fixed-outage DC OPF with (N1)-(N6). The code enumerates every subset of the jobs eligible in week t, keeps the ones that crews and conflicts allow, prices each with LPs, and drops the electrically infeasible ones. The sets that remain form $\mathcal F_t$. The model keeps (S1)-(S4), replaces the network rows with $z_{tS}\ge0$, and adds:

**Objective.** Minimize the incremental cost of the outage set chosen in each week.

$$\min\sum_{t,S}[Q_t(S)-Q_t(\varnothing)]z_{tS}$$

**(C1) One configuration per week.** The weights on week t's feasible outage sets sum to one.

$$\sum_{S\in\mathcal F_t}z_{tS}=1\qquad\forall t$$

**(C2) Linking.** Job j is active in week t exactly when the chosen set contains its branch. This ties the schedule to the priced configuration.

$$y_{jt}=\sum_{S\in\mathcal F_t:\ j\in S}z_{tS}\qquad\forall j,t$$

With x binary, y is a 0/1 vector that only its own subset can reproduce, so z can stay continuous. C2 sets every z that contains a job outside the active set to zero. It also forces every remaining z with positive weight to contain each active job. One set survives. The reformulation is exact for the representative model. Enumeration grows exponentially with the number of jobs eligible in a week.

### Preventive N-1 variant (`--n-minus-one`)

The secure cost $Q^{N-1}_t(S)$ replaces $Q_t(S)$. One dispatch must satisfy (N1)-(N6) on the planned topology and these rows for every contingency $k\in E(S)\setminus X$, where $E(S)$ holds the in-service AC branches and $X$ the exceptions (B11, C11, B12-1, B13-2):

**(P1) Post-contingency limits.** After any single additional branch failure, every surviving branch stays within its continuous rating. Generation and HVDC stay at their pre-contingency values, and the LODF $L^S_{\ell k}$ of topology S moves the flow.

$$-F_\ell\le f_{\ell h}+L^S_{\ell k}f_{kh}\le F_\ell\qquad\forall \ell\in E(S)\setminus\{k\}$$

**(P2) Bridges.** A contingency that splits the network survives fixed injections only when its pre-contingency flow is zero. Each side then balances on its own.

$$f_{kh}=0\qquad\text{if }k\text{ is a bridge of topology }S$$

The code adds P1 rows by constraint generation until no overload exceeds $10^{-6}$ MW. A configuration with an infeasible secure LP leaves $\mathcal F_t$.

**Objective under N-1.** The increment subtracts the **ordinary** intact cost, so it includes the price of security:

$$\min\sum_{t,S}[Q^{N-1}_t(S)-Q_t(\varnothing)]z_{tS}+\sum_{t\notin T_J}\sum_{h\in H_t}\pi_h[Q^{N-1}_h(\varnothing)-Q_h(\varnothing)]$$

The second term is a constant. $T_J$ holds the weeks inside some job's window. The other weeks run the intact network, and their secure dispatch still costs more than the ordinary one. If one of those weeks has no secure dispatch, the code declares the model infeasible before any enumeration. The direct big-M model has no N-1 mode, because an extra failure can break the paths its big-M bounds rely on.

## Separable comparison

**Start cost.** Starting job j in week s costs the sum of its single-outage weekly increments over every week the job occupies. Each increment comes from pricing the branch out on its own against the intact network.

$$c_{js}=\sum_{t=s}^{s+p_j-1}[Q_t(\{j\})-Q_t(\varnothing)]$$

**Objective.** Minimize the total start cost.

$$\min\sum_{j,s}c_{js}x_{js}$$

**Constraints.** Only (S1)-(S4). The model has no network rows, so it never sees two outages interact. The joint network then prices its calendar. In general that calendar can be infeasible there. In the core case it is not.

`screen` prices single outages with shedding allowed at VOLL. Under hard service, the model refuses those costs if any single outage shed load, because a cost with shedding differs from the zero-shedding optimum. In the core case no single outage sheds.

## Daily feasibility master (`daily.py`)

The sweep asks a yes/no question per workload, on days $d=1..364$ and all 8,736 hours. Durations, windows and starts run in days. $y_{jd}$ follows (S2) with days in place of weeks. A logic-based Benders loop alternates a master MILP with secure dispatch checks: the preventive LP of (N1)-(N6) with (P1)-(P2), run on every hour of a day under that day's outage set. The verdict does not depend on the objective.

**Objective (steering only).** Spread jobs apart, so most days carry zero or one outage and reuse the precomputed single-outage table. Penalize starts that cover days on which the job's branch fails alone.

$$\min\sum_d w_d+20\sum_{j,s}n_{js}x_{js}$$

Here $n_{js}$ counts the days in $[s,s+p_j)$ on which branch $\ell(j)$ fails when out alone.

**(S1) One start.** As in the weekly model, with $S_j$ in days.

**(D1) Crews.** Each area runs at most two jobs per day. The code fixes each job's crew demand at one, as the study config specifies.

$$\sum_{j:a(j)=a}y_{jd}\le2\qquad\forall a,d$$

**(D2) Overlap count.** $w_d$ counts the jobs active on day d beyond the first. It feeds the objective and constrains nothing else.

$$w_d\ge\sum_j y_{jd}-1,\qquad w_d\ge0\qquad\forall d$$

**(K1) Single-branch capacity cuts.** A start is forbidden when it covers a day on which a capacity cut proves that branch's outage alone infeasible. The cut is monotone, so no added outage can rescue that day.

$$x_{js}=0\qquad\text{if some }d\in[s,s+p_j)\text{ is cut for }\{\ell(j)\}$$

**(K2) Multi-branch capacity cuts.** The jobs of a cut set U cannot all be active on a cut day, whatever else is out.

$$\sum_{j\in U}y_{jd}\le|U|-1\qquad\forall\,(U,d)\text{ cut},\ |U|\ge2$$

A capacity cut on U at day d exists when a connected bus group C, of at most 9 buses with at most 4 boundary lines, cannot import its net demand in some hour of d. With $R$ the boundary lines left in service when U is out, any secure dispatch imports at most

$$\min\Big(\sum_{\ell\in R}F_\ell,\ \min_{k\in R\setminus X}\sum_{\ell\in R\setminus\{k\}}F_\ell\Big)+\text{HVDC}_C.$$

The bound holds because injections stay fixed through each contingency and every surviving line keeps its rating under (P1)-(P2). Removing more lines shrinks R and the bound. The code refuses to run if a single-branch cut claims an hour that the LP table finds feasible.

**(E) Exact-set no-good cuts.** When the LP finds outage set S infeasible in some hour of day d, the active set on day d cannot equal S exactly. The cut says nothing about supersets or subsets, because planning out a branch can relieve or create overloads in DC flow.

$$\sum_{j\in S}y_{jd}-\sum_{k\notin S}y_{kd}\le|S|-1$$

The code also probes S at the peak-demand hour of every other day in its jobs' common window, and adds (E) for each probe that fails.

**Verdicts.**
- **Feasible:** a master calendar whose days all pass the dispatch check. That calendar is a full-hour witness.
- **Infeasible:** the master MILP has no solution, which proves that no calendar exists. A re-solve without the network cuts then attributes the cause to crews or to the network.
- **Unresolved:** the workload exhausts its time budget.

## Solver and checks

`scipy.optimize.milp` (HiGHS), with a 120 s limit per solve and a 1e-6 relative gap for the weekly models. Each returned calendar gets a window/crew/conflict check, a re-solve of fixed-outage LPs, and a replay on all 8,736 hours with flow audits. Any AC, HVDC or open-branch violation above 1e-5 MW raises an error. The replay proves feasibility and realized cost. It does not prove full-hour optimality. The secure LP retries a numerical solver failure (HiGHS status 4) with interior point, then dual simplex.

## Caveats

1. **Zero-shedding N-1 rules out 26 branches.** Planning out any of A3-A5, A8-A10, A19, A23, B3-B5, B8-B10, B19, B23, C3-C5 or C8-C10 leaves a load bus group on one line, and (P2) then demands zero flow on that line in every hour. Operators accept that exposure during maintenance, or plan post-contingency shedding. This model forbids both. C12-1, C13-2, C19 and C23 also fail in at least one hour of every day, so the daily model can never maintain them either. This one rule drives the daily feasibility rate.
2. **Knife-edge hours.** C2, C6 and C7 each fail N-1 in one hour, 5414 (13 August, 14:00), by 0.183 MW. C26 fails only in that hour, on a thermal limit. A sub-MW change in demand or availability flips these four verdicts. B11/C11 (15 MW short) and the 207/208 pocket (11 MW short) carry real margins.
3. **Mixed conservatism.** Continuous post-contingency ratings, preventive-only control and fixed HVDC make the model strict. Leaving out generator contingencies, ramps and commitment makes it lenient. The net bias on feasibility has no clear sign.
4. **Representative hours.** Most weekly runs optimize three hours per week, and their full-hour replay proves feasibility and realized cost, not optimality. The `full-hour` command and the lazy scheme in `ext_hour_generation.py` price all 168 hours of each week instead, and certify full-year optima for seven 10-job instances. Under the B11/C11 policy the secure calendar was optimal on representative hours but failed 20 actual hours.
5. **Two time scales.** The weekly models take a branch out for whole weeks. The daily model takes it out for whole days. Results from one do not transfer to the other.
6. **Infeasibility rests on LP tolerances.** Feasible daily verdicts carry a witness, and 200 sampled witnesses passed a fresh full-hour replay. Infeasible verdicts rest on capacity cuts and on HiGHS infeasibility detection (primal tolerance 1e-7). Interior point detects infeasibility less reliably than simplex, and the status-4 fallback relies on it.
7. **Master time slices.** The daily master restarts its search in each 120 s slice and discards the previous tree. That explains 32 of the 41 unresolved workloads (seed 10095, 16-18 jobs), which ended with no master solution and zero LP checks. The other 9 (seed 10049, 5-6 jobs) cycle through exact-set cuts (E) without converging. The attribution re-solve also stops at 120 s. If it times out, the code labels the workload "network" even when crews cause it.
