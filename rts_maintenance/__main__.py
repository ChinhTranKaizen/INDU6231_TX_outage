"""Run from the repository root: python -m rts_maintenance --help."""
import argparse
import json

from .prepare import prepare
from .source import fetch
from .synthesize import create_instance, suite, validate_instance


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
    command = commands.add_parser("generate", help="Generate one maintenance instance")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", required=True)
    command.add_argument("--seed", type=int, default=42)
    command.add_argument("--jobs", type=int, choices=[10, 20, 30], default=10)
    command.add_argument("--crews", type=int, choices=[1, 2], default=2)
    command.add_argument("--window", choices=["narrow", "wide"], default="narrow")
    command = commands.add_parser("validate", help="Validate a maintenance instance and witness")
    command.add_argument("instance")
    command.add_argument("--processed", default="data/processed")
    command = commands.add_parser("smoke", help="Solve baseline dispatch LPs at selected hours")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", default="reports/dispatch_smoke.json")
    command = commands.add_parser("audit-security", help="Audit intact-network preventive AC-branch N-1 feasibility")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--output", default="results/n_minus_one/baseline_audit.json")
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
    command.add_argument("--n-minus-one", action="store_true", help="Require preventive security for every additional in-service AC branch loss")
    command.add_argument("--instance", default="data/instances/s42_j10_k2_narrow")
    command.add_argument("--processed", default="data/processed")
    command.add_argument("--screening", default="data/screening/core10")
    command.add_argument("--output", help="Defaults to results/n_minus_one/core10 with N-1, otherwise results/core10_configuration")
    command.add_argument("--time-limit", type=float, default=120)
    command.add_argument("--relative-gap", type=float, default=1e-6)
    command.add_argument("--allow-shedding", action="store_true")
    command.add_argument("--full-hours", action="store_true")
    command.add_argument("--disp", action="store_true")
    args = parser.parse_args()
    if args.command == "fetch":
        result = fetch(args.raw, args.lock)
    elif args.command == "prepare":
        result = prepare(args.raw, args.output, args.lock)
    elif args.command == "suite":
        result = suite(args.processed, args.output)
    elif args.command == "generate":
        result = create_instance(args.processed, args.output, args.seed, args.jobs, args.crews, args.window)
    elif args.command == "validate":
        result = validate_instance(args.instance, args.processed)
    elif args.command == "audit-security":
        from .security import audit_security
        result = audit_security(args.processed, args.output, args.full_hours)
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
                                        args.n_minus_one)
    elif args.command == "benchmark-sizes":
        from .benchmarks import benchmark_sizes
        result = benchmark_sizes(args.jobs, args.processed, args.time_limit, not args.representative_only, args.disp)
    else:
        from .power import screen, smoke
        if args.command == "smoke":
            result = smoke(args.processed, args.output)
        else:
            result = screen(args.instance, args.processed, args.output)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
