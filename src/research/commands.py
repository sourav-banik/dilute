"""Historical research commands for the shared Dilute CLI."""

import argparse
from pathlib import Path

from ..data.commands import parse_period
from ..data.common import DEFAULT_DATA_DIR
from .coverage import build_design
from .design import DEFAULT_VALUE


def add_review_arguments(command: argparse.ArgumentParser) -> None:
    """Use the same calendar and funding policy for simulations and forecast inputs."""
    command.add_argument("--from-period", type=parse_period, help="Opening decision quarter, e.g. 2019Q4")
    command.add_argument("--through-period", type=parse_period, help="Last review quarter, inclusive")
    command.add_argument("--portfolio-id", help="One study portfolio, e.g. broad_market (default all)")
    command.add_argument("--cash-budget", type=float, default=2000.0, metavar="USD",
                         help="One-time cash reserve per path (default %(default)g)")
    command.add_argument("--starting-value", type=float, default=DEFAULT_VALUE, metavar="USD",
                         help="Initial invested value per portfolio (default %(default)g)")
    command.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="Root containing processed data")


def run_research(argv: list[str], *, prog: str) -> int:
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    commands = parser.add_subparsers(dest="command", title="commands")
    design = commands.add_parser("design", help="Build portfolio definitions and quarterly coverage")
    funding = commands.add_parser("funding", help="Compare quarterly cash requirements and issuer overlap")
    funding.add_argument("--available-only", action="store_true",
                         help="Run a separate comparison using the eligible members of each purchase list")
    simulate = commands.add_parser("simulate", help="Carry ETF holdings and cash across quarterly reviews")
    compare = commands.add_parser("compare", help="Compare six strategies with identical starting holdings and cash")
    for command in (simulate, compare):
        add_review_arguments(command)
    funding.add_argument("--starting-value", type=float, default=DEFAULT_VALUE, metavar="USD",
                         help="Initial invested value per portfolio (default %(default)g)")
    for command in (design, funding):
        command.add_argument("--period", type=parse_period, help="One decision quarter, e.g. 2025Q1 (default all)")
        command.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="Root containing processed data")
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command in ("simulate", "compare"):
        from .simulation import run_simulation

        return run_simulation(args.data_dir, args.from_period, args.through_period, args.portfolio_id,
                              args.starting_value, args.cash_budget, compare=args.command == "compare")
    if args.command == "funding":
        from .funding import run_funding

        return run_funding(args.data_dir, args.period, args.starting_value, available_only=args.available_only)
    build_design(args.data_dir, args.period)
    return 0
