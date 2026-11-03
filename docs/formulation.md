# Scheduling formulation

The model picks a start week for every mandatory job, which fixes the set of branches out of service each week, and minimizes weighted dispatch cost with zero shedding. It leaves out job deferral, unit commitment and storage. [n_minus_one.md](n_minus_one.md) adds contingencies.

## Inputs and variables

- Jobs $j$ on branch $\ell(j)$ with duration $p_j$, release $r_j$, inclusive deadline $d_j$, area $a(j)$ and crew demand $b_j$. Starts $S_j=\{r_j,\ldots,d_j-p_j+1\}$.
- Weeks $t=1..52$, crews $K_{at}$, conflict pairs $\mathcal C$.
- Representative hours $h\in H_t$ with weight $\pi_h$, demand $D_{nh}$, availability $\overline G_{gh}$, cost $c_g$.
- Branch $B_\ell=100/(X_\ell\tau_\ell)$ MW/rad, rating $F_\ell$, big-M $M_\ell$ ([data.md](data.md)).
- $x_{js}\in\{0,1\}$ start, $y_{jt}\in[0,1]$ activity (binary by definition), $G_{gh}\ge0$, flows $f_{\ell h}$, angles $\theta_{nh}$, HVDC $q_h\in[-100,100]$.

## Direct MILP (`optimize`)

$$\min\ \sum_t\sum_{h\in H_t}\pi_h\sum_g c_g G_{gh}$$

$$\sum_{s\in S_j}x_{js}=1,\qquad y_{jt}=\sum_{s\in S_j:\ s\le t\lt s+p_j}x_{js},\qquad \sum_{j:a(j)=a} b_jy_{jt}\le K_{at},\qquad y_{jt}+y_{kt}\le1\ \ (j,k)\in\mathcal C$$

$$\sum_{g\in G_n}G_{gh}+\sum_{\ell:r(\ell)=n}f_{\ell h}-\sum_{\ell:o(\ell)=n}f_{\ell h}+\mathrm{DCnet}_{nh}=D_{nh},\qquad 0\le G_{gh}\le\overline G_{gh}$$

Fixed branches obey $f_{\ell h}=B_\ell(\theta_{o(\ell)h}-\theta_{r(\ell)h})$ and $|f_{\ell h}|\le F_\ell$. A branch maintained by job j obeys

$$|f_{\ell h}|\le F_\ell(1-y_{jt(h)}),\qquad |f_{\ell h}-B_\ell(\theta_{o(\ell)h}-\theta_{r(\ell)h})|\le M_\ell y_{jt(h)}.$$

Zeroing the flow while keeping the angle equation would force equal endpoint angles across an open branch, so the angle row relaxes instead. The code subtracts intact-network cost and works in thousands of USD, so the MIP gap measures the maintenance increment. Labor cost drops out because every job is mandatory with fixed duration and crew. In the core case only weeks 5-17 (39 representative hours) carry decisions.

## Exact weekly configurations (`optimize-configurations`)

Dispatch has no inter-hour coupling, so each weekly outage set S has its own cost $Q_t(S)$, the weighted fixed-outage DC OPF optimum. The code enumerates the sets that crews and conflicts allow, prices each with LPs, drops the electrically infeasible ones (giving $\mathcal F_t$) and adds

$$\sum_{S\in\mathcal F_t}z_{tS}=1,\qquad y_{jt}=\sum_{S\in\mathcal F_t:j\in S}z_{tS},\qquad \min\sum_{t,S}[Q_t(S)-Q_t(\varnothing)]z_{tS}.$$

With x binary, y is a 0/1 vector that only its own subset can reproduce, so z can stay continuous. The reformulation is exact for the representative model. Enumeration grows exponentially with the number of jobs eligible in a week.

## Separable comparison

$$c_{js}=\sum_{t=s}^{s+p_j-1}[Q_t(\{j\})-Q_t(\varnothing)],\qquad \min\sum_{j,s}c_{js}x_{js}$$

under the same scheduling rows and with no network rows. Its calendar is then priced in the joint network. In general it can be infeasible there. In the core case it is not.

## Solver and checks

`scipy.optimize.milp` (HiGHS), with a 120 s limit per solve and a 1e-6 relative gap. Each returned calendar gets a window/crew/conflict check, a re-solve of fixed-outage LPs, and a replay on all 8,736 hours with flow audits. Any AC, HVDC or open-branch violation above 1e-5 MW raises an error. The replay proves feasibility and realized cost. It does not prove full-hour optimality.
