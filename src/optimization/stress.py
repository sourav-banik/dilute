"""Compare buy-only plans under separate rallies in the largest companies."""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

import pandas as pd

from ..exposure import Balances, ExposureMatrix, portfolio_exposure
from .optimizer import WEIGHT_TOLERANCE, PurchasePlan, optimize_purchases

RALLY = 0.20
DEFAULT_TOP = 5


@dataclass(frozen=True)
class RallyResult:
    company_id: str
    fund_values_usd: pd.Series
    companies: pd.DataFrame

    @property
    def max_weight(self) -> float:
        return float(self.companies["weight"].max())


@dataclass(frozen=True)
class StressComparison:
    current: PurchasePlan
    robust: PurchasePlan
    pre_rally_cap: float
    starting_rallies: dict[str, RallyResult]
    current_rallies: dict[str, RallyResult]
    robust_rallies: dict[str, RallyResult]

    @property
    def extra_cash_usd(self) -> float | None:
        current = self.current.required_cash_usd
        robust = self.robust.required_cash_usd
        return None if current is None or robust is None else max(0.0, robust - current)


def pre_rally_limit(company_cap: Decimal | float) -> float:
    """Largest weight w satisfying (1 + RALLY) * w / (1 + RALLY * w) <= cap."""
    cap = float(company_cap)
    if not 0 < cap <= 1:
        raise ValueError("Company cap must be greater than 0 and at most 1.")
    return cap / (1 + RALLY * (1 - cap))


def simulate_rally(matrix: ExposureMatrix, balances: Balances, company_id: str) -> RallyResult:
    """Reprice one company across every fund, keeping share counts unchanged."""
    if company_id not in matrix.companies.index:
        raise ValueError(f"Unknown company ID: {company_id}")
    companies = portfolio_exposure(matrix, balances)
    row = matrix.companies.index.get_loc(company_id)
    # Only the selected issuer gains dollars. Reprice the ETF balances using
    # its row and keep cash and other excluded assets in the portfolio total.
    growth = 1 + RALLY * matrix.weights.getrow(row).toarray().ravel()
    values = pd.Series(
        [float(balances.get(ticker, 0)) for ticker in matrix.tickers],
        index=matrix.tickers, name="value_usd",
    ) * growth
    companies.at[company_id, "exposure_usd"] *= 1 + RALLY
    companies["weight"] = companies["exposure_usd"] / values.sum()
    return RallyResult(company_id, values, companies)


def rally_caps(starting: pd.Series, company_cap: Decimal | float, top_n: int = DEFAULT_TOP):
    """Freeze the largest positive exposures before any trades are made."""
    if not isinstance(top_n, int) or isinstance(top_n, bool) or top_n < 1:
        raise ValueError("The number of companies to stress must be a positive integer.")
    targets = starting[starting > 0].nlargest(top_n).index
    caps = pd.Series(float(company_cap), index=starting.index)
    # Only the rallying company's weight can increase in each scenario.
    caps.loc[targets] = pre_rally_limit(company_cap)
    return caps, targets


def compare_rallies(
    matrix: ExposureMatrix, balances: Balances, eligible_tickers: Iterable[str],
    company_cap: Decimal | float, top_n: int = DEFAULT_TOP,
) -> StressComparison:
    """Find the cheapest current and scenario-safe plans for the same purchase menu."""
    limit = pre_rally_limit(company_cap)
    eligible = tuple(eligible_tickers)
    current = optimize_purchases(matrix, balances, eligible, company_cap)
    caps, targets = rally_caps(current.before["weight"], company_cap, top_n)
    robust = optimize_purchases(matrix, balances, eligible, caps)

    def scenarios(plan: PurchasePlan | None = None) -> dict[str, RallyResult]:
        if plan is not None and not plan.feasible:
            return {}
        invested = {ticker: float(amount) for ticker, amount in balances.items()}
        if plan is not None:
            for ticker, amount in plan.purchases_usd.items():
                invested[ticker] = invested.get(ticker, 0.0) + amount
        return {key: simulate_rally(matrix, invested, key) for key in targets}

    robust_rallies = scenarios(robust)
    if any(result.max_weight > float(company_cap) + WEIGHT_TOLERANCE for result in robust_rallies.values()):
        raise RuntimeError("The purchase plan failed a simulated rally cap check.")
    return StressComparison(current, robust, limit, scenarios(), scenarios(current), robust_rallies)
