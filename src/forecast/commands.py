"""Build and evaluate quarterly top-up forecasts."""

import argparse
from pathlib import Path

from ..data.common import DEFAULT_DATA_DIR
from ..research.commands import add_review_arguments


def run_forecast(argv: list[str], *, prog: str) -> int:
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    commands = parser.add_subparsers(dest="command", title="commands")
    build = commands.add_parser("build", help="Pair current portfolio features with next-quarter top-ups")
    add_review_arguments(build)
    evaluate = commands.add_parser("evaluate", help="Compare forecasts on successive held-out review dates")
    reserve = commands.add_parser("reserve", help="Compare historical and boosted 90th-percentile reserves")
    for command in (evaluate, reserve):
        source = command.add_mutually_exclusive_group()
        source.add_argument("--dataset", type=Path, help="Path to a forecast build dataset.csv")
        source.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="Data root for dataset discovery")
        command.add_argument("--min-train-dates", type=int, default=4, metavar="N",
                             help="Minimum distinct training review dates (default %(default)s)")
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0

    if args.command == "reserve":
        from .reserve import run_reserve

        return run_reserve(args.data_dir, args.dataset, args.min_train_dates)
    if args.command == "evaluate":
        from .evaluation import run_evaluation

        return run_evaluation(args.data_dir, args.dataset, args.min_train_dates)
    from .dataset import build_dataset

    return build_dataset(args.data_dir, args.from_period, args.through_period, args.portfolio_id,
                         args.starting_value, args.cash_budget)
