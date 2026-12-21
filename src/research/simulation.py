"""Quarterly reviews with a finite cash reserve and no portfolio resets."""

from dataclasses import dataclass, field
from datetime import date
from itertools import product
from math import fsum, isclose, isfinite
from pathlib import Path

import duckdb

from ..data.common import write_csv
from ..data.nport import open_history
from ..exposure import ExposureMatrix, portfolio_exposure
from ..exposure.filings import DatedMatrix
from ..optimization import TradePlan
from ..optimization.optimizer import CASH_TOLERANCE, WEIGHT_TOLERANCE
from .coverage import quarters
from .design import BASELINE, CAPS, Portfolio, PurchaseList, Quarter, portfolios, purchase_lists
from .funding import load_matrix
from .strategies import STRATEGIES, plan_trades, trigger
from .valuation import Account, Fund, Return, public_returns


@dataclass
class Simulation:
    recipe: Portfolio
    menu: str
    cap: float
    account: Account
    reviews: list[dict] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    strategy: str = "minimum"

    @property
    def key(self) -> dict:
        return dict(portfolio_id=self.recipe.portfolio_id, menu=self.menu, company_cap=self.cap)

    def review(self, quarter: Quarter, menu: PurchaseList, matrix: ExposureMatrix | None,
               rates: dict[tuple[Fund, date], Return], issue: str = "") -> None:
        day = date.fromisoformat(quarter.decision_date)
        if self.reviews and day <= self.reviews[-1]["review_date"]:
            raise ValueError("Quarterly reviews must run once each in date order.")
        account = self.account
        previous = account.marked_through
        account.advance(day, rates)
        row = dict(**self.key, archive_period=quarter.period, review_date=day,
                   menu_available=not quarter.gap and not menu.missing,
                   marked_through=account.marked_through, status="unavailable", reason="",
                   opening_cash_usd=account.cash, observed_invested_usd=None,
                   largest_company_id=None, before_weight=None, breach=None, excess_pp=None,
                   required_cash_usd=None, shortfall_usd=None, contribution_usd=0.0,
                   remaining_cash_usd=account.cash, after_weight=None, compliant=None)
        self.reviews.append(row)
        if issue or quarter.gap or matrix is None:
            row["reason"] = issue or quarter.gap or "No public holdings matrix"
            return
        observed = account.observed_balances()
        if not observed:
            row["reason"] = "No starting holdings or no invested value remaining"
            return
        if previous == account.marked_through and previous < day:
            row.update(status="pending_returns", reason="No new complete quarter public for all held classes")
            return

        missing = set(observed).difference(quarter.eligible)
        if missing:
            row["reason"] = "No validated holdings for " + "|".join(cid for _, cid in sorted(missing))
            return
        balances = {quarter.eligible[k]: v for k, v in observed.items()}
        before = portfolio_exposure(matrix, balances)
        weights = before["weight"]
        largest = weights.idxmax()
        peak = float(weights.at[largest])
        breach = peak > self.cap + WEIGHT_TOLERANCE
        row.update(observed_invested_usd=fsum(balances.values()), largest_company_id=largest,
                   before_weight=peak, breach=breach, excess_pp=100 * (peak - self.cap) if breach else 0.0,
                   after_weight=peak, compliant=not breach)
        if self.strategy == "do_nothing":
            row.update(status="held", required_cash_usd=0.0, shortfall_usd=0.0)
            return
        if peak <= trigger(self.strategy, self.cap) + WEIGHT_TOLERANCE:
            row.update(status="within_cap", required_cash_usd=0.0, shortfall_usd=0.0)
            return
        if menu.missing:
            row["reason"] = "Missing purchase funds " + "|".join(menu.missing)
            return
        try:
            plan = plan_trades(self.strategy, matrix, balances, menu.tickers, self.cap, account.cash, before)
        except RuntimeError as exc:
            row.update(status="solver_error", reason=str(exc))
            return
        self._apply_plan(quarter, row, plan)

    def _apply_plan(self, quarter: Quarter, row: dict, plan: TradePlan) -> None:
        """Check funding before recording orders under permanent IDs."""
        day = row["review_date"]
        account = self.account
        spent = plan.cash_used_usd
        if spent is None:
            row["status"] = "infeasible"
            return
        shortfall = spent - account.cash
        row["required_cash_usd"] = spent
        if shortfall > CASH_TOLERANCE:
            row.update(status="insufficient_cash", shortfall_usd=shortfall)
            return

        identities = {ticker: key for key, ticker in quarter.eligible.items()}
        buys = {identities[t]: amount for t, amount in plan.purchases_usd.items()}
        sales = {identities[t]: amount for t, amount in plan.sales_usd.items()}
        if not isclose(fsum(buys.values()), spent + fsum(sales.values()), abs_tol=CASH_TOLERANCE):
            raise RuntimeError(f"Trade funding does not reconcile on {day}.")
        account.purchases[day] = buys
        if sales:
            account.sales[day] = sales
        account.cash = max(0.0, account.cash - spent)
        row.update(status="repaired" if row["breach"] else "protected", shortfall_usd=0.0,
                   contribution_usd=spent, remaining_cash_usd=account.cash,
                   after_weight=plan.max_weight, compliant=True)
        for sid, cid in sorted(buys.keys() | sales.keys()):
            trade = dict(**self.key, review_date=day, ticker=quarter.eligible[sid, cid],
                         series_id=sid, class_id=cid, buy_usd=buys.get((sid, cid), 0.0))
            if self.strategy == "buy_and_sell":
                trade["sale_usd"] = sales.get((sid, cid), 0.0)
            self.trades.append(trade)


def annotate_breaches(reviews: list[dict]) -> None:
    """Label follow-up only after all decisions. A repair cannot mask a pre-trade breach."""
    next_breach = None
    gap = False
    for i in reversed(range(len(reviews))):
        row = reviews[i]
        row.update(next_breach_date=None, quarters_to_breach=None, next_breach_company_id=None,
                   next_breach_excess_pp=None, follow_up=None)
        if row["compliant"]:
            if next_breach is not None:
                row.update(next_breach_date=reviews[next_breach]["review_date"],
                           next_breach_company_id=reviews[next_breach]["largest_company_id"],
                           next_breach_excess_pp=reviews[next_breach]["excess_pp"],
                           quarters_to_breach=next_breach - i,
                           follow_up="observed_after_gap" if gap else "observed")
            else:
                row["follow_up"] = "censored_with_gap" if gap else "censored"
        if row["breach"]:
            next_breach, gap = i, False
        elif row["breach"] is None:
            gap = True


def save_simulations(output: Path, paths: list[Simulation]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    ledger, positions = [], []
    for path in paths:
        annotate_breaches(path.reviews)
        # Opening allocation and initial repair precede the first return interval.
        initial = path.reviews[0]
        closing = initial["observed_invested_usd"]
        if closing is not None:
            closing += initial["contribution_usd"]
        for review in path.reviews[1:]:
            day = review["review_date"]
            entry, details = path.account.reconcile(day)
            if entry["status"] == "verified" and closing is not None and not isclose(
                closing, entry["opening_invested_usd"], abs_tol=1e-8, rel_tol=1e-12
            ):
                raise RuntimeError(f"Opening balance does not match the previous close on {day}.")
            closing = entry["closing_invested_usd"]
            if not isclose(review["opening_cash_usd"], review["remaining_cash_usd"] + entry["new_contributions_usd"],
                           abs_tol=CASH_TOLERANCE, rel_tol=1e-12):
                raise RuntimeError(f"Contribution does not match the reserve withdrawal on {day}.")
            key = dict(**path.key, quarter_end=day)
            ledger.append(dict(**key, **entry))
            positions.extend(dict(**key, **detail) for detail in details)
        spent = fsum(t["buy_usd"] for t in path.trades)
        if not isclose(path.reviews[0]["opening_cash_usd"], spent + path.account.cash, abs_tol=1e-8):
            raise RuntimeError(f"Cash reserve failed to reconcile for {path.key}.")

    key = ("portfolio_id", "menu", "company_cap")
    write_csv(output / "reviews.csv", paths[0].reviews[0].keys(), (r for p in paths for r in p.reviews))
    write_csv(output / "trades.csv", (*key, "review_date", "ticker", "series_id", "class_id", "buy_usd"),
              (r for p in paths for r in p.trades))
    write_csv(output / "ledger.csv", ledger[0].keys(), ledger)
    write_csv(output / "positions.csv", (*key, "quarter_end", "series_id", "class_id", "opening_usd",
              "return_fraction", "last_release", "monthly_accessions", "gain_usd", "purchase_usd",
              "closing_usd"), positions)
    verified = sum(row["status"] == "verified" for row in ledger)
    print(f"{verified:,}/{len(ledger):,} calendar quarters reconciled across {len(paths):,} paths")
    print(f"Simulation reports saved under {output}")


def _initial_paths(first: Quarter, recipes: list[Portfolio], starting_value: float,
                   cash_budget: float, compare: bool) -> list[Simulation]:
    """Resolve each starting portfolio once and give every policy its own balances."""
    opening = date.fromisoformat(first.decision_date)
    menus = purchase_lists(first)
    strategies = STRATEGIES if compare else ("minimum",)
    paths = []
    for recipe in recipes:
        _, missing = first.resolve(recipe.tickers)
        initial = {} if missing else {BASELINE[t]: starting_value * recipe.weight_per_fund for t in recipe.tickers}
        for menu, cap, strategy in product(menus, CAPS, strategies):
            account = Account(opening, initial.copy(), cash_budget, keep_ledger=not compare)
            paths.append(Simulation(recipe, menu.name, cap, account, strategy=strategy))
    return paths


def _review_returns(root: Path, paths: list[Simulation], day: date):
    """Query once for all held classes, including those awaiting settlement of a sale."""
    earliest = day
    funds = set()
    for path in paths:
        account = path.account
        if not account.positions and not account.purchases:
            continue
        earliest = min(earliest, account.marked_through)
        funds.update(account.positions)
        for trade_date, buys in account.purchases.items():
            if trade_date >= account.marked_through:
                funds.update(buys)
    if earliest == day or not funds:
        return {}
    with open_history(root) as db:
        return public_returns(db, earliest, day, funds)


def prepare_simulation(root: Path, start: str | None, through: str | None, portfolio_id: str | None,
                       starting_value: float, cash_budget: float, *, compare: bool = False):
    """Start research and forecasting from identical dates, holdings and reserves."""
    if not isfinite(starting_value) or starting_value <= 0 or not isfinite(cash_budget) or cash_budget < 0:
        raise ValueError("Starting value must be positive and cash budget nonnegative. Both must be finite.")
    dates = [q for q in quarters(root) if (not start or q.period >= start) and (not through or q.period <= through)]
    if len(dates) < 2 or (start and dates[0].period != start) or (through and dates[-1].period != through):
        raise ValueError("Choose at least two consecutive review quarters within the study history.")
    recipes = [p for p in portfolios() if portfolio_id is None or p.portfolio_id == portfolio_id]
    if not recipes:
        raise ValueError("Unknown portfolio ID. Use a portfolio_id from the design report.")

    return dates, _initial_paths(dates[0], recipes, starting_value, cash_budget, compare)


def review_quarter(root: Path, q: Quarter, paths: list[Simulation]) -> tuple[DatedMatrix | None, bool]:
    """Advance every path once, leaving the current public snapshot available to callers."""
    print(f"{q.period}  Reviewing {len(paths):,} portfolios and policies", flush=True)
    day = date.fromisoformat(q.decision_date)
    menus = {menu.name: menu for menu in purchase_lists(q)}
    issue, rates, matrix = "", {}, None
    try:
        rates = _review_returns(root, paths, day)
        if not q.gap:
            matrix = load_matrix(root, q)
    except (OSError, ValueError, duckdb.Error) as exc:
        issue = str(exc)
        print(f"{q.period}  {issue}", flush=True)
    for path in paths:
        path.review(q, menus[path.menu], matrix, rates, issue)
    return matrix, bool(issue) or any(p.reviews[-1]["status"] == "solver_error" for p in paths)


def run_simulation(root: Path, start: str | None, through: str | None, portfolio_id: str | None,
                   starting_value: float, cash_budget: float, *, compare: bool = False) -> int:
    dates, paths = prepare_simulation(root, start, through, portfolio_id, starting_value, cash_budget,
                                     compare=compare)
    errors = False
    for q in dates:
        _, failed = review_quarter(root, q, paths)
        errors |= failed

    study = "strategies" if compare else "simulation"
    output = root / "results/research" / study / f"{dates[0].period}-{dates[-1].period}" / (portfolio_id or "all")
    if compare:
        from .comparison import save_comparison

        save_comparison(output, paths, starting_value)
    else:
        save_simulations(output, paths)
    return int(errors)
