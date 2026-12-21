"""Data pipeline commands for the shared Dilute CLI."""

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from .common import DEFAULT_DATA_DIR, PERIOD

STAGES = ("collect", "process", "universe", "history", "returns")


def parse_period(value: str) -> str:
    period = value.upper()
    if not PERIOD.fullmatch(period):
        raise argparse.ArgumentTypeError("Use a filing quarter such as 2019Q4.")
    return period


def build_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    commands = parser.add_subparsers(dest="command", title="commands", metavar="COMMAND")

    def command(name: str, description: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=description, description=description)
        sub.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR,
                         help="Root for sec/ and processed/ (default: the project's data/ folder)")
        return sub

    pipeline = command("all", "Run " + " -> ".join(STAGES))
    pipeline.add_argument("--from-stage", choices=STAGES, default=STAGES[0],
                          help="First stage to run (default: collect)")
    # A pipeline run covers every quarter and uses the normal build options.
    pipeline.set_defaults(period=None, force=False, repair=False, as_of=None, through=None)
    download = command("collect", "Download SEC archives and share class records")
    for sub in (pipeline, download):
        sub.add_argument("--refresh", action="store_true", help="Download again even if locally cached")
        sub.add_argument("--user-agent", default=os.getenv("SEC_USER_AGENT"),
                         help="Name and contact email for the SEC, or set SEC_USER_AGENT")

    convert = command("process", "Convert N-PORT archives to Parquet")
    screen = command("universe", "Screen ETF share classes by quarter")
    for sub in (convert, screen):
        sub.add_argument("--period", type=parse_period, help="One quarter, e.g. 2019Q4 (default all)")
    mode = convert.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="Rebuild completed quarters")
    mode.add_argument("--repair", action="store_true", help="Read all columns and rebuild failed tables")

    filings = command("history", "Build DuckDB history or query a decision date")
    filings.add_argument("--as-of", type=date.fromisoformat, metavar="YYYY-MM-DD",
                         help="Query the existing database through the end of this date")
    filings.add_argument("--series-id", type=str.upper, help="Show one series with --as-of")

    coverage = command("returns", "Calculate quarterly returns and coverage")
    checks = command("validate", "Reconcile stock weights and check optimization eligibility")
    checks.add_argument("--period", type=parse_period, help="One decision quarter, e.g. 2019Q4")
    coverage.add_argument("--period", type=parse_period, help="One decision quarter, e.g. 2019Q4")
    coverage.add_argument("--through", type=date.fromisoformat, metavar="YYYY-MM-DD",
                          help="Last public date for outcomes (default latest completed quarter end)")

    holding = command("trace", "Trace a filing to its fund and holdings")
    holding.add_argument("--period", type=parse_period, required=True)
    holding.add_argument("--accession", help="Default to the first filing with assets and holdings")
    holding.add_argument("--holding-id", help="Show a specific holding within the accession")
    holding.add_argument("--limit", type=int, default=10, help="Holdings to display")

    exposures = command("companies", "Show company exposures for a dated portfolio")
    exposures.add_argument("--as-of", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    selection = exposures.add_mutually_exclusive_group()
    selection.add_argument("--ticker", type=str.upper, help="One eligible ETF")
    selection.add_argument("--series-id", type=str.upper, help="Inspect a series even outside the screen")
    exposures.add_argument("--limit", type=int, default=10, help="Number of companies to show")
    return parser


def run_command(name: str, args: argparse.Namespace) -> int:
    root = args.data_dir
    if name == "collect":
        from .collect import SecClient, collect

        if not args.user_agent or "@" not in args.user_agent:
            raise ValueError("Supply --user-agent with your name and contact email.")
        return collect(root, SecClient(args.user_agent), refresh=args.refresh)
    if name == "process":
        from .process import process

        return process(root, args.period, args.force, args.repair)
    if name == "universe":
        from . import universe

        return universe.build(root, args.period)
    if name == "history":
        from . import history

        if args.as_of:
            history.lookup(root, args.as_of, args.series_id)
            return 0
        return history.build(root)
    if name == "returns":
        from . import returns

        return returns.build(root, args.period, args.through)
    if name == "validate":
        from . import validation

        return validation.build(root, args.period)
    if name == "trace":
        from .trace import trace

        folder = root / "processed" / "nport" / args.period
        trace(folder, args.accession, args.limit, args.holding_id)
        return 0
    if name == "companies":
        from . import companies
        from .nport import open_history

        with open_history(root) as db:
            companies.report(db, args.as_of, args.ticker, args.series_id, args.limit)
        return 0
    raise ValueError(f"Unknown data command {name}")


def run_data(argv: list[str], *, prog: str) -> int:
    """Run the requested data stages and return their exit status to the CLI."""
    parser = build_parser(prog)
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "history" and args.series_id and not args.as_of:
        parser.error("--series-id requires --as-of")
    if args.command == "companies" and args.limit < 1:
        parser.error("--limit must be positive")

    import duckdb

    pipeline = args.command == "all"
    stages = STAGES[STAGES.index(args.from_stage):] if pipeline else (args.command,)
    for stage in stages:
        if pipeline:
            print(f"Running {stage}...", flush=True)
        try:
            status = run_command(stage, args)
        except (OSError, ValueError, duckdb.Error) as exc:
            if stage == "returns":
                print(f"Returns calculation failed: {exc}", file=sys.stderr)
                return 1
            parser.error(f"{stage}: {exc}")
        if status:
            if pipeline:
                print(f"Stopped at {stage}. Check the reported gaps or errors before continuing.")
            return status
    return 0
