"""Current portfolio analysis shared by the terminal and application."""

from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from math import isfinite
from pathlib import Path

import duckdb
import pandas as pd

from . import exposure
from .data import nport
from .data.common import DEFAULT_DATA_DIR
from .exposure.filings import DatedMatrix, Filing
from .inputs import PortfolioInput, parse_cap, parse_date, parse_eligible, parse_usd, portfolio_balances
from .optimization import PurchasePlan, TradePlan, minimize_concentration, minimize_sales, optimize_purchases
from .optimization.optimizer import WEIGHT_TOLERANCE
from .optimization.stress import DEFAULT_TOP, StressComparison, compare_rallies

DECLINE = 0.20


@dataclass(frozen=True)
class BudgetAlternative:
    """Two independent plans at the same cash ceiling, both starting from the original holdings."""

    cash_ceiling_usd: Decimal
    minimum_concentration: TradePlan
    minimum_sales: TradePlan


@dataclass(frozen=True)
class CashForecast:
    """Optional next-quarter estimates for this portfolio and review date."""

    top_up_usd: float
    positive_probability: float | None = None
    reserve_usd: float | None = None

    def __post_init__(self):
        if not isfinite(self.top_up_usd) or self.top_up_usd < 0:
            raise ValueError("Forecast top-up must be finite and nonnegative.")
        if self.reserve_usd is not None and (not isfinite(self.reserve_usd) or self.reserve_usd < 0):
            raise ValueError("Forecast reserve must be finite and nonnegative.")
        if self.positive_probability is not None and not 0 <= self.positive_probability <= 1:
            raise ValueError("Forecast probability must be between 0 and 1.")


@dataclass(frozen=True)
class PortfolioAnalysis:
    analysis_date: date
    holdings: dict[str, Decimal]
    eligible_tickers: tuple[str, ...]
    company_cap: Decimal
    cash_budget_usd: Decimal | None
    exposures: pd.DataFrame
    minimum_purchases: PurchasePlan
    budget_alternatives: tuple[BudgetAlternative, ...]
    warnings: tuple[str, ...]
    forecast: CashForecast | None = None
    filings: dict[str, Filing] = field(default_factory=dict)
    stress: StressComparison | None = None

    @property
    def portfolio_value_usd(self) -> Decimal:
        return sum(self.holdings.values(), Decimal(0))

    @property
    def company_cap_pct(self) -> float:
        """Convert in decimal arithmetic before passing percentages to charts and CSVs."""
        return float(self.company_cap * 100)

    @property
    def shortfall_usd(self) -> float | None:
        return self.minimum_purchases.shortfall_usd(self.cash_budget_usd)

    @property
    def status(self) -> str:
        if not self.minimum_purchases.feasible:
            return "impossible_limit"
        return "insufficient_cash" if self.shortfall_usd else "feasible"

    @property
    def minimum_sales(self) -> TradePlan | None:
        """Sale-funded plan for the requested ceiling, if one was supplied."""
        return self.budget_alternatives[-1].minimum_sales if self.budget_alternatives else None


def downside_table(result: PortfolioAnalysis, company_id: str) -> pd.DataFrame:
    """Compare the same single-company decline across plans, including each cash ceiling."""
    original = result.minimum_purchases.before
    if company_id not in original.index:
        raise ValueError(f"Unknown company ID: {company_id}")
    before = float(original.at[company_id, "exposure_usd"])
    cap = float(result.company_cap)
    starting_value = float(result.portfolio_value_usd)
    company = original.loc[company_id].get("company_name", company_id)
    rows = []

    def add(plan, after, cash, sales=0.0, ceiling=None):
        row = dict(analysis_date=result.analysis_date.isoformat(), company_id=company_id,
                   company_cap_pct=result.company_cap_pct, within_cap=None, company=company,
                   plan=plan, feasible=after is not None, cash_ceiling_usd=ceiling,
                   cash_used_usd=cash, sales_usd=None, before_usd=before, after_usd=None, decline_pct=100 * DECLINE)
        if after is not None:
            # Only the selected company falls. Reinvested sales do not increase portfolio value.
            exposure = float(after.at[company_id, "exposure_usd"])
            loss = exposure * DECLINE
            row.update(within_cap=after["weight"].max() <= cap + WEIGHT_TOLERANCE,
                       sales_usd=sales, after_usd=exposure, loss_usd=loss, loss_avoided_usd=before * DECLINE - loss,
                       value_after_decline_usd=starting_value + cash - loss)
        rows.append(row)

    add("No trades", original, 0.0)
    minimum = result.minimum_purchases
    add("Minimum cash", minimum.after, minimum.required_cash_usd)
    if result.stress:
        robust = result.stress.robust
        add("Rally protection", robust.after, robust.required_cash_usd)
    for option in result.budget_alternatives:
        ceiling = float(option.cash_ceiling_usd)
        for label, trade in (("Lowest concentration", option.minimum_concentration),
                             ("Minimum sales", option.minimum_sales)):
            add(label, trade.after, trade.cash_used_usd, trade.total_sales_usd, ceiling)
    return pd.DataFrame(rows)


def load_analysis_matrix(root: Path, day: date, holdings: exposure.Balances,
                         eligible: tuple[str, ...]) -> exposure.ExposureMatrix:
    """Resolve held and eligible tickers together so all plans use identical company IDs."""
    tickers = {ticker for ticker, value in holdings.items() if value} | set(eligible)
    try:
        with nport.open_history(root) as db:
            return exposure.load_weight_matrix(db, day, tickers)
    except duckdb.Error as exc:
        raise ValueError(f"Could not read the filing history: {exc}") from exc


def _alternatives(matrix, holdings, eligible, cap, budget, include_scenarios):
    if budget is None:
        return ()
    # Deduplicate cent-rounded ceilings for small budgets, including zero.
    steps = 4 if include_scenarios else 1
    ceilings = sorted({(budget * i / steps).quantize(Decimal("0.01")) for i in range(steps + 1)})
    return tuple(BudgetAlternative(
        ceiling,
        minimize_concentration(matrix, holdings, eligible, ceiling),
        minimize_sales(matrix, holdings, eligible, cap, ceiling),
    ) for ceiling in ceilings)


def _warnings(plan, budget, alternatives):
    if "is_uncertain" in plan.before:
        count = int(plan.before["is_uncertain"].sum())
        if count:
            yield f"Uncertain issuer matches in the held or eligible ETFs: {count}. Review the company IDs."
    if not plan.feasible:
        yield "No finite combination of eligible purchases can meet every company cap."
    elif shortfall := plan.shortfall_usd(budget):
        yield f"The minimum purchase plan exceeds the cash budget by ${shortfall:,.2f}."
    if alternatives and not alternatives[-1].minimum_sales.feasible:
        yield "The cap is infeasible at the requested cash ceiling even with sales and reinvestment."


def analyze_portfolio(
    portfolio: PortfolioInput, *, analysis_date: date | str, eligible_tickers: Iterable[str],
    company_cap: Decimal | float | str, cash_budget: Decimal | float | str | None = 0,
    data_dir: Path | str = DEFAULT_DATA_DIR,
    forecast_provider: Callable[[PortfolioAnalysis], CashForecast | None] | None = None,
    include_scenarios: bool = False, top_companies: int = DEFAULT_TOP,
) -> PortfolioAnalysis:
    """Analyze ticker balances, a CSV path or an open CSV text stream without printing or exporting.

    The minimum purchase plan is independent of the budget. A positive budget
    includes a zero-cash comparison. Explicit None requests only the minimum.
    Include scenarios to sample intermediate cash ceilings and stress the same snapshot.
    Optional providers run after the current plans have been calculated.
    """
    day = parse_date(str(analysis_date))
    cap = parse_cap(str(company_cap))
    budget = None if cash_budget is None else parse_usd(str(cash_budget), "Cash budget")
    eligible = parse_eligible(eligible_tickers)
    holdings = portfolio_balances(portfolio)

    matrix = load_analysis_matrix(Path(data_dir), day, holdings, eligible)
    stress = compare_rallies(matrix, holdings, eligible, cap, top_companies) if include_scenarios else None
    plan = stress.current if stress else optimize_purchases(matrix, holdings, eligible, cap)
    # Eligible-only companies remain in the optimizer's before/after tables.
    current = plan.before.loc[plan.before["exposure_usd"] > 0].sort_values(
        "weight", ascending=False, kind="stable"
    )
    alternatives = _alternatives(matrix, holdings, eligible, cap, budget, include_scenarios)
    result = PortfolioAnalysis(day, holdings, eligible, cap, budget, current, plan, alternatives,
                               tuple(_warnings(plan, budget, alternatives)),
                               filings=matrix.filings if isinstance(matrix, DatedMatrix) else {},
                               stress=stress)
    if forecast_provider is None:
        return result

    # A missing forecast, model dependency or prediction failure cannot erase
    # the current analysis. Data and solver errors above still reach the caller.
    try:
        # The frozen result still contains mutable trade dictionaries and tables.
        forecast = forecast_provider(deepcopy(result))
        if isinstance(forecast, CashForecast):
            return replace(result, forecast=forecast)
        warning = "No matching forecast is available for this portfolio and date."
    except Exception as exc:
        warning = f"Forecast unavailable: {exc}"
    return replace(result, warnings=(*result.warnings, warning))
