"""Buy-only and sale-funded ETF plans under company concentration limits."""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from math import fsum

import numpy as np
import pandas as pd
from scipy.optimize import linprog
from scipy.sparse import hstack

from ..exposure import Balances, ExposureMatrix, portfolio_exposure

WEIGHT_TOLERANCE = 1e-10
CASH_TOLERANCE = 1e-8
SOLVER_OPTIONS = {"primal_feasibility_tolerance": 1e-10, "dual_feasibility_tolerance": 1e-10}


@dataclass(frozen=True)
class PurchasePlan:
    """Amounts are continuous USD. A missing minimum means no finite plan exists."""

    required_cash_usd: float | None
    required_cash_fraction: float | None
    purchases_usd: dict[str, float]
    before: pd.DataFrame
    after: pd.DataFrame | None

    @property
    def feasible(self) -> bool:
        return self.required_cash_usd is not None

    def shortfall_usd(self, budget: Decimal | float | None) -> float | None:
        """Cash still needed for a finite plan, when a budget was provided."""
        if budget is None or self.required_cash_usd is None:
            return None
        gap = self.required_cash_usd - float(budget)
        return gap if gap > CASH_TOLERANCE else 0.0


@dataclass(frozen=True)
class TradePlan:
    """A budgeted allocation. Only external cash increases portfolio value."""

    cash_used_usd: float | None
    purchases_usd: dict[str, float]
    sales_usd: dict[str, float]
    before: pd.DataFrame
    after: pd.DataFrame | None

    @property
    def feasible(self) -> bool:
        return self.after is not None

    @property
    def total_sales_usd(self) -> float | None:
        return fsum(self.sales_usd.values()) if self.feasible else None

    @property
    def max_weight(self) -> float | None:
        return float(self.after["weight"].max()) if self.after is not None else None


def _inputs(matrix: ExposureMatrix, balances: Balances, eligible_tickers: Iterable[str]):
    allowed = set(eligible_tickers)
    missing = allowed.difference(matrix.tickers)
    if missing:
        raise ValueError(f"No company weights for eligible ETFs: {', '.join(sorted(missing))}")
    before = portfolio_exposure(matrix, balances)
    total = fsum(float(value) for value in balances.values())
    columns = [i for i, ticker in enumerate(matrix.tickers) if ticker in allowed]
    return before, total, columns


def _budget(value: Decimal | float) -> float:
    budget = float(value)
    if not np.isfinite(budget) or budget < 0:
        raise ValueError("Cash budget must be finite and nonnegative.")
    return budget


def _solve(objective, constraints, limits, equality, bounds, tie_break=None):
    """Solve one LP, optionally breaking ties while fixing the primary optimum."""
    # HiGHS drops coefficients below 1e-9. Use percentage points in all
    # company inequalities so small stakes survive both budget and cap solves.
    constraints = constraints * 100
    limits = limits * 100

    def run(cost, equalities, targets):
        return linprog(cost, A_ub=constraints, b_ub=limits, A_eq=equalities, b_eq=targets,
                       bounds=bounds, method="highs", options=SOLVER_OPTIONS)

    row, rhs = equality
    solution = run(objective, [row], [rhs])
    if solution.status == 2:
        return None
    if solution.success and tie_break is not None:
        solution = run(tie_break, [row, objective], [rhs, solution.fun])
    if not solution.success:
        raise RuntimeError(f"ETF optimization failed: {solution.message}")
    return solution.x


def _checked_plan(matrix, balances, before, buys, sells, cash, budget, weight_limit):
    """Verify funding, inventory and company weights using the actual trades."""
    purchases = {matrix.tickers[i]: float(x) for i, x in buys if x > 0}
    sales = {matrix.tickers[i]: float(x) for i, x in sells if x > 0}
    updated = {ticker: float(value) for ticker, value in balances.items()}
    for ticker, amount in sales.items():
        if amount > updated[ticker] + CASH_TOLERANCE:
            raise RuntimeError(f"Sale exceeds the holding in {ticker}.")
        updated[ticker] = max(0.0, updated[ticker] - amount)
    for ticker, amount in purchases.items():
        updated[ticker] = updated.get(ticker, 0.0) + amount

    spent = fsum(purchases.values())
    funding = float(cash) + fsum(sales.values())
    funded = np.isclose(spent, funding, rtol=1e-10, atol=CASH_TOLERANCE)
    if not funded or not 0 <= cash <= budget + CASH_TOLERANCE:
        raise RuntimeError("Trade plan failed the cash flow check.")
    after = portfolio_exposure(matrix, updated)
    if (after["weight"] > weight_limit + WEIGHT_TOLERANCE).any():
        raise RuntimeError("Trade plan failed the company weight check.")
    return TradePlan(max(0.0, float(cash)), purchases, sales, before, after)


def minimize_concentration(
    matrix: ExposureMatrix, balances: Balances, eligible_tickers: Iterable[str],
    cash_budget: Decimal | float,
) -> TradePlan:
    """Minimize the largest company weight without sales, using at most the budget."""
    budget = _budget(cash_budget)
    before, total, columns = _inputs(matrix, balances, eligible_tickers)
    if budget == 0 or not columns:
        return TradePlan(0.0, {}, {}, before, before.copy())

    # Express purchases y and the starting portfolio share a as fractions of
    # final value. Then sum(y) + a = 1 and a >= total / (total + budget).
    # Minimize z subject to W @ y + current_weights * a <= z for every company.
    current = before["weight"].to_numpy()
    n = len(columns)
    constraints = hstack((matrix.weights[:, columns], current[:, None],
                          -np.ones((len(current), 1))), format="csr")
    solution = _solve(
        np.r_[np.zeros(n + 1), 1.0], constraints, np.zeros(len(current)),
        (np.r_[np.ones(n + 1), 0.0], 1.0),
        [(0, None)] * n + [(total / (total + budget), 1), (0, None)],
        tie_break=np.r_[np.zeros(n), -1.0, 0.0],  # Keep the most cash among tied plans.
    )
    if solution is None or solution[-2] <= 0:
        raise RuntimeError("Could not recover a finite buy-only allocation.")
    purchases = solution[:n] * (total / solution[-2])
    cash = fsum(purchases)
    # The conversion from fractions can put a binding plan a few floating
    # point steps over its ceiling. Check weights again after correcting it.
    if cash > budget and np.isclose(cash, budget, rtol=1e-10, atol=CASH_TOLERANCE):
        purchases *= budget / cash
        cash = budget
    return _checked_plan(matrix, balances, before, zip(columns, purchases, strict=True), (),
                         cash, budget, solution[-1])


def _company_limits(index: pd.Index, company_cap: Decimal | float | pd.Series) -> np.ndarray:
    """Align scalar or company-specific limits with the sparse matrix rows."""
    if isinstance(company_cap, pd.Series):
        ids = company_cap.index
        if not ids.is_unique or len(ids) != len(index) or not index.isin(ids).all():
            raise ValueError("Company caps must match the matrix company IDs.")
        caps = company_cap.reindex(index).to_numpy(dtype=float)
    else:
        caps = np.full(len(index), float(company_cap))
    if not np.isfinite(caps).all() or (caps <= 0).any() or (caps > 1).any():
        raise ValueError("Company cap must be greater than 0 and at most 1.")
    return caps


def _cap_plan(matrix, balances, eligible_tickers, company_cap, *, budget):
    before, total, columns = _inputs(matrix, balances, eligible_tickers)
    caps = _company_limits(before.index, company_cap)
    if (before["weight"] <= caps + 1e-14).all():
        return TradePlan(0.0, {}, {}, before, before.copy())
    if not columns:
        return TradePlan(None, {}, {}, before, None)

    # Only the sales problem allows liquidation of existing holdings.
    # The purchase menu never restricts which holdings can be sold.
    held = [] if budget is None else [
        i for i, ticker in enumerate(matrix.tickers) if balances.get(ticker, 0) > 0
    ]
    n, m = len(columns), len(held)
    # Variables are purchases x, sales s and external cash t. Proceeds must
    # all be reinvested: sum(x) - sum(s) = t. Sales do not change total NAV.
    constraints = hstack((matrix.weights[:, columns], -matrix.weights[:, held],
                          -caps[:, None]), format="csr")
    remaining = caps * total - before["exposure_usd"].to_numpy()
    bounds = [(0, None)] * n + [(0, float(balances[matrix.tickers[i]])) for i in held] + [(0, budget)]
    cash_cost = np.r_[np.zeros(n + m), 1.0]
    sale_cost = np.r_[np.zeros(n), np.ones(m), 0.0]
    solution = _solve(
        cash_cost if budget is None else sale_cost, constraints, remaining,
        (np.r_[np.ones(n), -np.ones(m), -1.0], 0.0), bounds,
        tie_break=cash_cost if budget else None,
    )
    if solution is None:
        return TradePlan(None, {}, {}, before, None)
    return _checked_plan(matrix, balances, before, zip(columns, solution[:n], strict=True),
                         zip(held, solution[n:-1], strict=True), solution[-1],
                         np.inf if budget is None else budget, caps)


def optimize_purchases(
    matrix: ExposureMatrix, balances: Balances, eligible_tickers: Iterable[str],
    company_cap: Decimal | float | pd.Series,
) -> PurchasePlan:
    """Meet a common cap or a Series of caps indexed by company ID without selling."""
    plan = _cap_plan(matrix, balances, eligible_tickers, company_cap, budget=None)
    cash = plan.cash_used_usd
    fraction = cash / fsum(float(value) for value in balances.values()) if plan.feasible else None
    return PurchasePlan(cash, fraction, plan.purchases_usd, plan.before, plan.after)


def minimize_sales(
    matrix: ExposureMatrix, balances: Balances, eligible_tickers: Iterable[str],
    company_cap: Decimal | float, cash_budget: Decimal | float = 0,
) -> TradePlan:
    """Minimize total ETF dollars sold, then external cash, while meeting every cap."""
    return _cap_plan(matrix, balances, eligible_tickers, company_cap, budget=_budget(cash_budget))
