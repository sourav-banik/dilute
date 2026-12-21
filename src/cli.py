"""Dilute ETF data, portfolio analysis and optimization."""

import argparse
import csv
import sys
from pathlib import Path

from .data.common import DEFAULT_DATA_DIR
from .inputs import parse_cap, parse_date, parse_eligible, parse_usd, portfolio_balances

PROGRAM = "python -m src.cli"
COMMANDS = {
    "data": "Run the data pipeline or an individual data command",
    "research": "Define the study, compare funding and test quarterly strategies",
    "forecast": "Build quarterly datasets and evaluate top-up and reserve forecasts",
    "validate": "Check a portfolio CSV and its analysis inputs",
    "analyze": "Show current exposures, minimum purchases, budget alternatives and sales",
    "exposure": "Show current company dollars and weights",
    "optimize": "Find minimum purchases and compare budgeted plans",
    "stress": "Compare rallies and downside losses across trade plans",
    "full-universe": "Optimize across all validated ETFs and save a reconciliation report",
}


def _legacy_args(argv: list[str]) -> list[str]:
    """Translate the original flag-based CLI before parsing the selected command."""
    if not argv or not argv[0].startswith("-") or argv[0] in ("-h", "--help"):
        return argv
    for flag in ("--exposure", "--optimize", "--stress", "--full-universe"):
        if flag in argv:
            args = argv.copy()
            args.remove(flag)
            return [flag[2:], *args]
    return ["validate", *argv]


def _portfolio_parser(command: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"{PROGRAM} {command}", description=COMMANDS[command])
    parser.add_argument("--portfolio", type=Path, required=True, help="Portfolio CSV path")
    parser.add_argument("--analysis-date", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="Root containing processed data")
    parser.add_argument("--company-cap", required=command != "exposure", help="Fraction, e.g. 0.10 for 10%%")
    parser.add_argument("--cash-budget", required=command == "validate", help="New cash ceiling in USD, including zero")
    if command == "analyze":
        parser.set_defaults(cash_budget="0")
    if command == "full-universe":
        parser.set_defaults(eligible_tickers=None)
    else:
        parser.add_argument("--eligible-tickers", nargs="+", metavar="TICKER", required=command != "exposure")
    if command == "stress":
        from .optimization.stress import DEFAULT_TOP

        parser.add_argument("--top-companies", type=int, default=DEFAULT_TOP,
                            help="Largest starting companies to test (default %(default)s)")
    return parser


def _show_settings(analysis_date, holdings, eligible, cap, budget):
    print(f"Analysis date: {analysis_date}")
    print(f"Portfolio total: ${sum(holdings.values()):,.2f}")
    if eligible:
        print(f"Eligible purchases: {', '.join(eligible)}")
    if cap is not None:
        print(f"Company cap: {cap:%}")
    if budget is not None:
        print(f"Cash budget: ${budget:,.2f}")


def _run_portfolio(command: str, argv: list[str]) -> int:
    parser = _portfolio_parser(command)
    args = parser.parse_args(argv)
    if command == "stress" and args.top_companies < 1:
        parser.error("--top-companies requires a positive integer.")
    if command in ("analyze", "optimize", "stress"):
        from .analysis import analyze_portfolio
        from .optimization.commands import show_analysis, show_stress
        from .optimization.stress import DEFAULT_TOP

        result = analyze_portfolio(args.portfolio, analysis_date=args.analysis_date,
                                   eligible_tickers=args.eligible_tickers, company_cap=args.company_cap,
                                   cash_budget=args.cash_budget, data_dir=args.data_dir,
                                   include_scenarios=command == "stress",
                                   top_companies=getattr(args, "top_companies", DEFAULT_TOP))
        _show_settings(result.analysis_date, result.holdings, result.eligible_tickers,
                       result.company_cap, result.cash_budget_usd)
        if command == "stress":
            show_stress(result)
        else:
            show_analysis(result, include_exposures=command == "analyze")
        return 0
    analysis_date = parse_date(args.analysis_date)
    eligible = parse_eligible(args.eligible_tickers or ())
    cap = parse_cap(args.company_cap) if args.company_cap is not None else None
    budget = parse_usd(args.cash_budget, "Cash budget") if args.cash_budget is not None else None
    holdings = portfolio_balances(args.portfolio)

    _show_settings(analysis_date, holdings, eligible, cap, budget)
    if command == "exposure":
        from .exposure.commands import show_exposure

        show_exposure(args.data_dir, analysis_date, holdings)
    elif command == "full-universe" and cap is not None:
        from .optimization.commands import show_universe

        show_universe(args.data_dir, analysis_date, holdings, cap, budget)
    return 0


def main(argv: list[str] | None = None) -> int:
    commands = "\n".join(f"  {name:16} {description}" for name, description in COMMANDS.items())
    parser = argparse.ArgumentParser(
        prog=PROGRAM, usage="%(prog)s COMMAND [OPTIONS]", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"commands:\n{commands}\n\nUse {PROGRAM} COMMAND --help for command options.",
    )
    parser.add_argument("command", choices=COMMANDS, metavar="COMMAND", help=argparse.SUPPRESS)
    parser.add_argument("options", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    argv = _legacy_args(sys.argv[1:] if argv is None else argv)
    if not argv:
        parser.print_help()
        return 0
    args = parser.parse_args(argv)
    if args.command == "data":
        from .data.commands import run_data

        return run_data(args.options, prog=f"{PROGRAM} data")
    try:
        if args.command == "research":
            from .research.commands import run_research

            return run_research(args.options, prog=f"{PROGRAM} research")
        if args.command == "forecast":
            from .forecast.commands import run_forecast

            return run_forecast(args.options, prog=f"{PROGRAM} forecast")
        return _run_portfolio(args.command, args.options)
    except (OSError, csv.Error, ValueError, RuntimeError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
