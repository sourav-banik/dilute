"""Quarterly trading rules. All six are measured against the original cap."""

from math import fsum

import numpy as np

from ..exposure import ExposureMatrix, portfolio_exposure
from ..optimization import TradePlan, minimize_sales, optimize_purchases, pre_rally_limit
from ..optimization.optimizer import WEIGHT_TOLERANCE
from ..optimization.stress import rally_caps

STRATEGIES = ("do_nothing", "equal_purchases", "minimum", "buffer", "stress_aware", "buy_and_sell")
BUFFER = 0.01


def trigger(strategy: str, cap: float) -> float:
    """The largest initial weight determines whether protective buying is needed."""
    if strategy == "buffer":
        return cap - BUFFER
    if strategy == "stress_aware":
        return pre_rally_limit(cap)
    return cap


def _equal_purchases(matrix, balances, tickers, cap, before) -> TradePlan:
    """Find the least money that works when every eligible ETF gets equal dollars."""
    impossible = TradePlan(None, {}, {}, before, None)
    if not tickers:
        return impossible
    columns = {ticker: i for i, ticker in enumerate(matrix.tickers)}
    blend = np.asarray(matrix.weights[:, [columns[t] for t in tickers]].mean(axis=1)).ravel()
    # Each company requires x * (cap - blend) >= exposure - cap * NAV.
    # Start at the largest lower bound, then check upper bounds from companies
    # that would become more concentrated as equal purchases grow.
    weights = before["weight"].to_numpy()
    over = weights > cap + WEIGHT_TOLERANCE
    room = cap - blend
    if np.any(room[over] <= 1e-14):
        return impossible
    fraction = np.max((weights[over] - cap) / room[over])
    cash = float(fraction * fsum(balances.values()))
    buys = dict.fromkeys(tickers, cash / len(tickers))
    updated = balances.copy()
    for ticker, value in buys.items():
        updated[ticker] = updated.get(ticker, 0) + value
    after = portfolio_exposure(matrix, updated)
    if after["weight"].max() > cap + WEIGHT_TOLERANCE:
        return impossible
    return TradePlan(cash, buys, {}, before, after)


def plan_trades(strategy: str, matrix: ExposureMatrix, balances: dict[str, float],
                tickers: tuple[str, ...], cap: float, cash: float, before) -> TradePlan:
    """Plan only after the strategy's trigger has been crossed."""
    if strategy == "buy_and_sell":
        return minimize_sales(matrix, balances, tickers, cap, cash)
    if strategy == "equal_purchases":
        return _equal_purchases(matrix, balances, tickers, cap, before)
    if strategy == "stress_aware":
        limits, _ = rally_caps(before["weight"], cap)
    elif strategy in ("minimum", "buffer"):
        limits = trigger(strategy, cap)
    else:
        raise ValueError(f"Unexpected trading strategy {strategy!r}.")
    plan = optimize_purchases(matrix, balances, tickers, limits)
    return TradePlan(plan.required_cash_usd, plan.purchases_usd, {}, plan.before, plan.after)
