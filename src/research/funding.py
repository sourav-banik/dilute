"""Independent quarter-end funding comparisons on the fixed study portfolios."""

from dataclasses import replace
from datetime import date
from itertools import combinations as pairs
from math import isfinite
from pathlib import Path
from statistics import fmean

import duckdb
import numpy as np

from ..data.common import write_csv
from ..data.nport import open_history
from ..exposure import ExposureMatrix, load_company_positions, portfolio_exposure
from ..exposure.filings import DatedMatrix, dated_matrix, screened_funds
from ..optimization import optimize_purchases
from .coverage import menu_inventory, quarters
from .design import DEFAULT_VALUE, Portfolio, Quarter, combinations, portfolios, purchase_lists
from .reports import save_reports


def load_matrix(root: Path, quarter: Quarter) -> DatedMatrix:
    """Read one public snapshot and check its class identities against the design."""
    day = date.fromisoformat(quarter.decision_date)
    with open_history(root) as db:
        screened, periods = screened_funds(db, day)
        funds = screened.loc[screened["optimization_eligible"]]
        actual = {(r.series_id, r.class_id): r.ticker for r in funds.itertuples()}
        if actual != quarter.eligible or len(actual) != len(funds):
            raise ValueError("ETF classes differ from the study. Refresh with python -m src.cli data validate.")
        positions = load_company_positions(db, day, funds, periods)
    return dated_matrix(positions, funds)


def holdings_overlap(matrix: ExposureMatrix, tickers: tuple[str, ...]) -> float | None:
    """Average pairwise sum of the smaller direct issuer weights, in NAV fractions."""
    if len(tickers) < 2:
        return None
    # Densify just the funds held by this portfolio.
    columns = [matrix.tickers.index(ticker) for ticker in tickers]
    weights = matrix.weights[:, columns].toarray().T
    return fmean(np.minimum(a, b).sum() for a, b in pairs(weights, 2))


def largest_only_fraction(weight: float, minimum_purchase_weight: float, cap: float) -> float | None:
    """Solve the single binding issuer inequality using the least exposed eligible ETF."""
    if weight <= cap + 1e-14:
        return 0.0
    if minimum_purchase_weight >= cap:
        return None
    # (weight + purchase_weight * x) / (1 + x) <= cap, with x in starting NAV units.
    return (weight - cap) / (cap - minimum_purchase_weight)


def evaluate_quarter(quarter: Quarter, matrix: ExposureMatrix | None, recipes: tuple[Portfolio, ...],
                     starting_value: float = DEFAULT_VALUE, *, available_only: bool = False) -> list[dict]:
    """Reset each recipe before trading. Never carry purchases or returns between dates."""
    if not isfinite(starting_value) or starting_value <= 0:
        raise ValueError("Starting value must be positive and finite.")
    if matrix is None and not quarter.gap:
        raise ValueError("A covered quarter requires a company weight matrix.")
    menus = purchase_lists(quarter)
    by_menu = {m.name: m.tickers for m in menus}
    columns = {ticker: i for i, ticker in enumerate(matrix.tickers)} if matrix is not None else {}
    results = []
    for recipe in recipes:
        cells = list(combinations(quarter, (recipe,), menus, available_only=available_only))
        for cell in cells:
            cell.update(starting_value_usd=starting_value, fund_count=len(recipe.tickers),
                        menu_size=len(by_menu[cell["menu"]]),
                        overlap=None, largest_company_id=None, largest_weight=None,
                        largest_status="unavailable", all_status="unavailable",
                        largest_cash_usd=None, largest_cash_fraction=None,
                        all_cash_usd=None, all_cash_fraction=None, extra_cash_fraction=None)
        results.extend(cells)
        held, missing = quarter.resolve(recipe.tickers)
        if missing or matrix is None:
            continue

        # These inputs depend on the starting portfolio, never on the menu or cap.
        balances = dict.fromkeys(held, starting_value * recipe.weight_per_fund)
        before = portfolio_exposure(matrix, balances)
        overlap = holdings_overlap(matrix, held)
        # The matrix is sorted by company ID, giving a deterministic tie break.
        largest = before["weight"].idxmax()
        weight = float(before.at[largest, "weight"])
        row = matrix.weights.getrow(before.index.get_loc(largest)).toarray().ravel()
        floor = {m.name: min(row[columns[t]] for t in m.tickers) for m in menus if m.tickers}

        for result in cells:
            result.update(overlap=overlap, largest_company_id=largest, largest_weight=weight)
            if result["reason"]:
                continue
            cap, menu = result["company_cap"], result["menu"]
            lower = largest_only_fraction(weight, float(floor[menu]), cap)
            if lower is None:
                # If even the best purchase cannot dilute this issuer, the full
                # problem is also infeasible. Both cash amounts stay missing.
                result.update(largest_status="infeasible", all_status="infeasible")
                continue
            result.update(largest_status="feasible", largest_cash_fraction=lower,
                          largest_cash_usd=lower * starting_value)
            if lower == 0:
                # The maximum starting weight satisfies the cap, so all do.
                required = 0.0
            else:
                try:
                    plan = optimize_purchases(matrix, balances, by_menu[menu], cap)
                except RuntimeError as exc:
                    result.update(all_status="solver_error", reason=str(exc))
                    continue
                if plan.required_cash_usd is None:
                    result["all_status"] = "infeasible"
                    continue
                required = plan.required_cash_usd
            fraction = required / starting_value
            if fraction + 1e-9 * max(1.0, lower) < lower:
                raise RuntimeError(f"Funding below the single-company minimum for {quarter.period} {recipe.portfolio_id}.")
            result.update(all_status="feasible", all_cash_usd=required, all_cash_fraction=fraction,
                          extra_cash_fraction=max(0.0, fraction - lower))
    return results


def run_funding(root: Path, period: str | None = None, starting_value: float = DEFAULT_VALUE,
                *, available_only: bool = False) -> int:
    """Run all common decision dates and write the chart even for quarters with gaps."""
    if not isfinite(starting_value) or starting_value <= 0:
        raise ValueError("Starting value must be positive and finite.")
    recipes = portfolios()
    rows, inventory = [], []
    errors = False
    for quarter in quarters(root, period):
        matrix = None
        print(f"{quarter.period}  Preparing quarter-end portfolios", flush=True)
        if not quarter.gap:
            try:
                matrix = load_matrix(root, quarter)
            except (OSError, ValueError, duckdb.Error) as exc:
                quarter = replace(quarter, eligible={}, gap=str(exc))
                errors = True
        cases = evaluate_quarter(quarter, matrix, recipes, starting_value, available_only=available_only)
        inventory.extend(menu_inventory(quarter))
        rows.extend(cases)
        failed = sum(r["all_status"] == "solver_error" for r in cases)
        errors |= failed > 0
        solved = sum(r["all_status"] in ("feasible", "infeasible") for r in cases)
        print(f"{quarter.period}  {solved:,}/{len(cases):,} evaluated, {failed} solver errors"
              + (f"  {quarter.gap}" if quarter.gap else ""), flush=True)
    prefix = "available-" if available_only else ""
    output = root / "results/research/funding" / (prefix + (period or "all"))
    save_reports(output, rows)
    write_csv(output / "menus.csv", inventory[0].keys(), inventory)
    print(f"Quarterly funding report saved under {output}")
    return int(errors)
