"""Match the study design to dated holdings validation and export coverage."""

import csv
from collections import defaultdict
from pathlib import Path

from ..data.common import PERIOD, available_periods, quarter_end, write_csv
from .design import BASELINE, CAPS, REFERENCES, SEED, Quarter, combinations, portfolios, purchase_lists

CELL_FIELDS = ("archive_period", "decision_date", "portfolio_id", "holding_tickers",
               "menu", "company_cap", "reason")


def _read(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def _quarter(period: str, summary: dict | None, rows: list[dict]) -> Quarter:
    day = quarter_end(period).isoformat()

    def gap(reason: str) -> Quarter:
        return Quarter(period, day, {}, reason)

    if not summary:
        return gap("Missing validation summary")
    if summary["status"] != "complete":
        return gap(summary["gap_reason"] or "Incomplete holdings validation")
    if summary["decision_date"] != day or any(row["decision_date"] != day for row in rows):
        return gap("Validation date mismatch")
    if str(len(rows)) != summary["eligible_classes"]:
        return gap("Incomplete validation class rows")

    # An incomplete menu would change the optimization problem for every
    # portfolio. Reconcile the published counts before using the quarter.
    eligible = {}
    symbols = set()
    for row in rows:
        flag = (row["optimization_eligible"] or "").strip().lower()
        if flag == "false":
            continue
        if flag != "true":
            return gap("Unknown eligibility status")
        key = (row["series_id"], row["class_id"])
        ticker = row["ticker"]
        if not all((*key, ticker)) or key in eligible or ticker in symbols:
            return gap("Missing or ambiguous ETF identity")
        eligible[key] = ticker
        symbols.add(ticker)
    if str(len(eligible)) != summary["optimization_eligible"]:
        return gap("Validation eligibility count mismatch")
    if not eligible:
        return gap("No eligible ETFs")
    return Quarter(period, day, eligible)


def quarters(root: Path, period: str | None = None):
    """Use the holdings-only reports, without conditioning on return availability."""
    if period is not None and not PERIOD.fullmatch(period):
        raise ValueError("Expected a filing quarter such as 2025Q1.")
    folder = root / "processed/validation"
    summary_path, classes_path = folder / "summary.csv", folder / "classes.csv"
    if not summary_path.is_file() or not classes_path.is_file():
        raise ValueError("Missing validation reports. Run python -m src.cli data validate first.")
    summaries = {}
    for row in _read(summary_path):
        key = row["archive_period"]
        if not PERIOD.fullmatch(key) or key in summaries:
            raise ValueError(f"Invalid or duplicate validation period {key!r}.")
        summaries[key] = row
    if period:
        periods = [period]
    else:
        # A missing archive can be absent from both reports. Keep its place
        # between decision dates even if the download manifest is offline.
        latest = max([*summaries, *available_periods(root)], default="")
        periods = [f"{year}Q{q}" for year in range(2019, int(latest[:4] or 0) + 1)
                   for q in range(1, 5) if "2019Q4" <= f"{year}Q{q}" <= latest]
    if not periods or periods[0] < "2019Q4":
        raise ValueError("The research design starts in 2019Q4.")
    rows = defaultdict(list)
    for row in _read(classes_path):
        key = row["archive_period"]
        if key in periods:
            rows[key].append(row)
    for key in periods:
        yield _quarter(key, summaries.get(key), rows[key])


def menu_inventory(quarter: Quarter):
    for menu in purchase_lists(quarter):
        yield dict(archive_period=quarter.period, decision_date=quarter.decision_date,
                   menu=menu.name, fund_count=len(menu.tickers), tickers="|".join(menu.tickers),
                   missing_tickers="|".join(menu.missing), gap_reason=quarter.gap)


def build_design(root: Path, period: str | None = None) -> Path:
    """Write fixed definitions and separate available and unavailable cells."""
    output = root / "results/research/design" / (period or "all")
    recipes = portfolios()
    coverage, lists, available, unavailable = [], [], [], []
    for quarter in quarters(root, period):
        menus = purchase_lists(quarter)
        lists.extend(menu_inventory(quarter))
        start, skipped = len(available), len(unavailable)
        for cell in combinations(quarter, recipes, menus):
            if cell["reason"]:
                unavailable.append(cell)
            else:
                available.append(cell)
        count = len(available) - start
        missing = len(unavailable) - skipped
        planned = len(recipes) * len(menus) * len(CAPS)
        if count + missing != planned:
            raise RuntimeError(f"Study counts do not reconcile for {quarter.period}.")
        coverage.append(dict(archive_period=quarter.period, decision_date=quarter.decision_date,
                             eligible_funds=None if quarter.gap else len(quarter.eligible), portfolios=len(recipes),
                             planned=planned, available=count, unavailable=missing,
                             gap_reason=quarter.gap))
        print(f"{quarter.period}  {count:,} available, {missing:,} unavailable"
              + (f"  {quarter.gap}" if quarter.gap else ""))

    output.mkdir(parents=True, exist_ok=True)
    definitions = [
        dict(portfolio_id=p.portfolio_id, kind="reference" if p.portfolio_id in REFERENCES else "random",
             fund_count=len(p.tickers), tickers="|".join(p.tickers),
             series_ids="|".join(BASELINE[t][0] for t in p.tickers),
             class_ids="|".join(BASELINE[t][1] for t in p.tickers), weight_per_fund=p.weight_per_fund,
             seed="" if p.portfolio_id in REFERENCES else SEED)
        for p in recipes
    ]
    write_csv(output / "portfolios.csv", definitions[0].keys(), definitions)
    write_csv(output / "menus.csv", lists[0].keys(), lists)
    write_csv(output / "available.csv", CELL_FIELDS, available)
    write_csv(output / "unavailable.csv", CELL_FIELDS, unavailable)
    write_csv(output / "summary.csv", coverage[0].keys(), coverage)
    print(f"{len(recipes)} portfolio definitions saved under {output}")
    return output
