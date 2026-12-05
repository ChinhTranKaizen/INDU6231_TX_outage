"""Run from the repository root: python -m rts_maintenance --help."""
import argparse
import json

from .prepare import prepare
from .source import fetch
from .synthesize import suite, validate_instance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("fetch", help="Download and verify pinned upstream files")
    command.add_argument("--raw", default="data/raw")
    command.add_argument("--lock", default="configs/source_lock.json")
    command = commands.add_parser("prepare", help="Build normalized network and hourly arrays")
    command.add_argument("--raw", default="data/raw")
    command.add_argument("--output", default="data/processed")
    command.add_argument("--lock", default="configs/source_lock.json")
    command = commands.add_parser("suite", help="Generate and validate all 36 default instances")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", default="data/instances")
    command = commands.add_parser("generate-daily", help="Generate one random daily geometric workload without conditioning on feasibility")
    command.add_argument("--output", required=True)
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--seed", type=int, default=42)
    command.add_argument("--jobs", type=int, choices=range(1, 21), default=10)
    command.add_argument("--mean-days", type=float, default=9)
    command.add_argument("--seasonal-percent", type=int, choices=[15, 30, 45], default=30)
    command.add_argument("--horizon-days", type=int, default=364)
    command.add_argument("--window-days", type=int, default=90)
    command.add_argument("--crews", type=int, default=2)
    command = commands.add_parser("experiment-grid", help="Write the 660-cell sweep parameter grid, without running simulations")
    command.add_argument("--config", default="configs/feasibility_study.json")
    command.add_argument("--output", default="data/experiments/grid.csv")
    command = commands.add_parser("sweep", help="Sample the sweep workloads and classify full-hour N-1 feasibility")
    command.add_argument("--config", default="configs/feasibility_study.json")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", required=True)
    command.add_argument("--workers", type=int, help="Parallel processes (default: CPU count - 1)")
    command.add_argument("--time-limit", type=float, default=600, help="Seconds per workload before it is unresolved")
    command.add_argument("--repetitions", type=int, default=100)
    command.add_argument("--seed-start", type=int, default=10000)
    command.add_argument("--pilot", action="store_true")
    command.add_argument("--plots", action="store_true", help="Requires the optional plotting dependencies")
    command = commands.add_parser("validate", help="Validate a maintenance instance and witness")
    command.add_argument("instance")
    command.add_argument("--processed", default="data/processed")
    command = commands.add_parser("smoke", help="Solve baseline dispatch LPs at selected hours")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", default="data/smoke/dispatch_smoke.json")
    command = commands.add_parser("audit-security", help="Audit intact-network preventive AC-branch N-1 feasibility")
    command.add_argument("--strict-contingencies", action="store_true", help="Include B11, C11, B12-1 and B13-2 instead of excepting them")
    command.add_argument("--contingency-exceptions", nargs="*", metavar="BRANCH",
                         help="Replace the default exception list, e.g. B11 C11 to reproduce the earlier policy (requires --output)")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output")
    command.add_argument("--full-hours", action="store_true")
    command = commands.add_parser("screen", help="Build weighted single-outage and start costs")
    command.add_argument("--instance", default="data/instances/s42_j10_k2_narrow")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", default="data/screening/core10")
    command = commands.add_parser("export-opl", help="Export one screened instance as OPL .dat parameters")
    command.add_argument("--instance", default="data/instances/s42_j10_k2_narrow")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--screening", default="data/screening/core10")
    command.add_argument("--output", default="data/opl/core10.dat")
    command = commands.add_parser("optimize", help="Solve separable and network-coupled maintenance MILPs with SciPy")
    command.add_argument("--instance", default="data/instances/s42_j10_k2_narrow")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--screening", default="data/screening/core10")
    command.add_argument("--output", default="results/core10")
    command.add_argument("--time-limit", type=float, default=120)
    command.add_argument("--relative-gap", type=float, default=1e-6)
    command.add_argument("--allow-shedding", action="store_true")
    command.add_argument("--full-hours", action="store_true")
    command.add_argument("--disp", action="store_true")
    command = commands.add_parser("benchmark-sizes", help="Solve and audit larger nested cases with exact joint configurations")
    command.add_argument("--jobs", nargs="+", type=int, choices=[10, 20, 30], default=[20, 30])
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--time-limit", type=float, default=120)
    command.add_argument("--representative-only", action="store_true")
    command.add_argument("--disp", action="store_true")
    command = commands.add_parser("optimize-configurations", help="Solve the exact joint-configuration reformulation for a small case")
    command.add_argument("--strict-contingencies", action="store_true", help="Include B11, C11, B12-1 and B13-2 in N-1 checks")
    command.add_argument("--contingency-exceptions", nargs="*", metavar="BRANCH",
                         help="Replace the default exception list, e.g. B11 C11 to reproduce the earlier policy (requires --output)")
    command.add_argument("--n-minus-one", action="store_true", help="Require preventive security for every additional in-service AC branch loss")
    command.add_argument("--instance", default="data/instances/s42_j10_k2_narrow")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--screening", default="data/screening/core10")
    command.add_argument("--output", help="Defaults to a separate result folder for each security policy")
    command.add_argument("--time-limit", type=float, default=120)
    command.add_argument("--relative-gap", type=float, default=1e-6)
    command.add_argument("--allow-shedding", action="store_true")
    command.add_argument("--full-hours", action="store_true")
    command.add_argument("--disp", action="store_true")
    command = commands.add_parser("heuristics", help="EDD rule and greedy comparators on the nested 10/20/30-job cases")
    command.add_argument("--jobs", nargs="+", type=int, choices=[10, 20, 30], default=[10, 20, 30])
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", default="results/heuristics")
    command.add_argument("--representative-only", action="store_true")
    command = commands.add_parser("sensitivity", help="Seed, crew and window sensitivity on the 10-job instances")
    command.add_argument("--seeds", nargs="+", type=int, default=[42, 43, 44])
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", default="results/sensitivity")
    command = commands.add_parser("full-hour", help="Configuration MILP priced on all 8,736 hours, with its separable counterpart")
    command.add_argument("instances", nargs="+", help="Instance names under data/instances, e.g. s42_j10_k2_narrow")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", default="results/sensitivity_full_hour")
    command.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if args.command == "fetch":
        result = fetch(args.raw, args.lock)
    elif args.command == "prepare":
        result = prepare(args.raw, args.output, args.lock)
    elif args.command == "suite":
        result = suite(args.processed, args.output)
    elif args.command == "generate-daily":
        from .experiments import generate_daily
        result = generate_daily(args.output, args.jobs, args.mean_days, args.seasonal_percent,
                                args.seed, args.processed, args.horizon_days, args.window_days, args.crews)
    elif args.command == "experiment-grid":
        from .experiments import experiment_grid
        result = experiment_grid(args.config, args.output)
    elif args.command == "sweep":
        from .sweep import run_sweep
        result = run_sweep(args.config, args.processed, args.output, args.repetitions,
                           args.seed_start, args.pilot, args.plots, args.workers, args.time_limit)
    elif args.command == "validate":
        result = validate_instance(args.instance, args.processed)
    elif args.command == "audit-security":
        from .security import audit_security
        result = audit_security(args.processed, args.output, args.full_hours, args.strict_contingencies,
                                args.contingency_exceptions)
    elif args.command == "export-opl":
        from .opl import export_opl
        result = export_opl(args.instance, args.processed, args.screening, args.output)
    elif args.command == "optimize":
        from .scheduling import optimize
        result = optimize(args.instance, args.processed, args.screening, args.output,
                          args.time_limit, args.relative_gap, args.allow_shedding, args.full_hours, args.disp)
    elif args.command == "optimize-configurations":
        from .configuration import optimize_configuration
        result = optimize_configuration(args.instance, args.processed, args.screening, args.output,
                                        args.time_limit, args.relative_gap, args.allow_shedding, args.full_hours, args.disp,
                                        args.n_minus_one, args.strict_contingencies, args.contingency_exceptions)
    elif args.command == "benchmark-sizes":
        from .benchmarks import benchmark_sizes
        result = benchmark_sizes(args.jobs, args.processed, args.time_limit, not args.representative_only, args.disp)
    elif args.command == "heuristics":
        from .heuristics import run_heuristics
        result = run_heuristics(args.jobs, args.processed, args.output, not args.representative_only)
    elif args.command == "sensitivity":
        from .sensitivity import run_sensitivity
        result = run_sensitivity(args.seeds, processed=args.processed, output=args.output)
    elif args.command == "full-hour":
        from .sensitivity import run_full_hour
        result = run_full_hour(args.instances, args.processed, args.output, workers=args.workers)
    else:
        from .power import screen, smoke
        if args.command == "smoke":
            result = smoke(args.processed, args.output)
        else:
            result = screen(args.instance, args.processed, args.output)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
