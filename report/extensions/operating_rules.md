# Operating rules: price of calendar policies (extension `operating_rules`)

Code: `rts_maintenance/ext_operating_rules.py` (run `python -m rts_maintenance.ext_operating_rules --full-hour-core`), `rts_maintenance/ext_operating_rules_report.py` (summary + table). Results: `results/extensions/operating_rules/` (`summary.json`, per-instance JSON, calendars CSV). LaTeX: `report/extensions/operating_rules.tex`.

Rules are rows on x/y added to a `ConfigurationModel` subclass; configurations are priced once per instance.

- Precedence (R1): `y_jt + y_kt <= 1` for each parallel pair = "one finishes before the other starts", either order, no order binary needed. Fixed-order variants (-1 first, -2 first) use `sum s*x_ks >= sum (s+p_j)*x_js`.
- Spacing (R2): at least g idle weeks between jobs on parallel circuits; bus-sharing pairs equal parallel pairs in all six instances.
- Cap (R3): `sum_j y_jt <= U`, U = 2, 3.
- Blackout (R4): all windows lie in weeks 5-23, so summer weeks 26-36 never bind (price 0). Binding blackouts: top-k mean net-load weeks inside the windows, busiest weeks of the unconstrained calendar, and the largest feasible peak set.

Exact core prices (all 8,736 hours priced, unconstrained optimum USD 57,071): precedence 5,103; spacing g=1 5,519; g=2 6,029; cap U=3 0; U=2 1,817; peak-week blackout 1,990; busiest-week blackout 6,784; largest feasible peak blackout 98,264; combined 11,451. Infeasible: circuit -2 first, 2 or 3 peak weeks, 3 busiest weeks. Representative-hour prices are dominated by pricing noise (see the .tex).
