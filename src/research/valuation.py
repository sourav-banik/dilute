"""Point-in-time ETF returns and quarter-end investment accounting."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from math import fsum, isclose

from ..data.returns import month_end, quarter

Fund = tuple[str, str]  # SEC series ID, class ID
Balances = dict[Fund, float]


@dataclass(frozen=True)
class Return:
    fraction: float
    published: date
    accessions: str


def public_returns(db, start: date, review: date, funds: set[Fund]) -> dict[tuple[Fund, date], Return]:
    """Use the latest public revision at this review for each exact class and month."""
    if not funds or start >= review:
        return {}
    # The final forward.csv vintage may include reports or amendments released
    # later. Resolve vintages before assembling the three calendar months.
    # Keep absent class rows as missing observations, as in forward_returns.
    # Otherwise an overlapping filing could silently supply a conflicting month.
    series, classes = zip(*sorted(funds), strict=True)
    rows = db.execute("""
        WITH held AS (SELECT unnest(?) AS series_id, unnest(?) AS class_id)
        SELECT f.series_id, h.class_id, f.holdings_date, f.public_release_date,
               f.accession_number, r.monthly_total_return1, r.monthly_total_return2,
               r.monthly_total_return3
        FROM reports_as_of(?) f
        JOIN held h ON h.series_id = f.series_id
        LEFT JOIN monthly_total_return r ON r.archive_period = f.archive_period
          AND r.accession_number = f.accession_number AND r.class_id = h.class_id
        WHERE f.holdings_date > ? AND f.holdings_date <= ?
    """, [series, classes, review, start, review]).fetchall()
    observations = defaultdict(list)
    for sid, cid, end, published, accession, *values in rows:
        key = (sid, cid)
        for offset, value in enumerate(values, -2):
            month = month_end(end, offset)
            if start < month <= review:
                target = month_end(month, (-month.month) % 3)  # Next calendar quarter-end, inclusive.
                observations[key, target].append((month, value, published, accession))

    rates = {}
    for key, sources in observations.items():
        # Missing and duplicate observations cannot substitute for a month.
        if len(sources) != 3 or len({s[0] for s in sources}) != 3:
            continue
        sources.sort(key=lambda s: s[0])
        result = quarter([(s[0], s[1]) for s in sources], holdings_usable=True)
        if result["usable"]:
            rates[key] = Return(float(result["quarter_return_pct"]) / 100,
                                max(s[2] for s in sources), "|".join(s[3] for s in sources))
    return rates


def add_purchases(balances: Balances, buys: Balances) -> Balances:
    updated = balances.copy()
    for key, amount in buys.items():
        updated[key] = updated.get(key, 0.0) + amount
    return updated


@dataclass
class Account:
    # Positions are marked *before* trades at this date. Purchases are dated
    # separately so a late report never earns a return on a later contribution.
    marked_through: date
    positions: Balances
    cash: float
    purchases: dict[date, Balances] = field(default_factory=dict)
    outcomes: dict[date, dict] = field(default_factory=dict)
    sales: dict[date, Balances] = field(default_factory=dict)
    keep_ledger: bool = True

    def _after_trades(self, day: date, balances: Balances, *, settle: bool = False) -> Balances:
        """Cap sale orders at available inventory, preserving the external contribution."""
        buys = self.purchases.get(day, {})
        orders = self.sales.get(day)
        if not orders:
            return add_purchases(balances, buys)
        # A delayed return may reveal a loss between the last public valuation
        # and the trade date. Reduce reinvestment pro rata, never borrow or
        # short the ETF. Keep the original orders in the decision log.
        sold = {k: min(amount, balances.get(k, 0.0)) for k, amount in orders.items()}
        shortfall = fsum(orders.values()) - fsum(sold.values())
        if shortfall > 0:
            scale = max(0.0, 1 - shortfall / fsum(buys.values()))
            buys = {k: value * scale for k, value in buys.items() if value * scale > 0}
            if settle:
                self.purchases[day] = buys
                self.sales[day] = sold
        remaining = {k: v - sold.get(k, 0.0) for k, v in balances.items() if v > sold.get(k, 0.0)}
        return add_purchases(remaining, buys)

    def observed_balances(self) -> Balances:
        """Latest joint mark plus subsequent buys at cost, without estimating returns."""
        invested = self.positions.copy()
        for day in self.purchases:
            if day >= self.marked_through:
                invested = self._after_trades(day, invested)
        return invested

    def advance(self, review: date, rates: dict[tuple[Fund, date], Return]) -> None:
        """Settle contiguous quarters only. Previously settled results stay frozen."""
        while self.marked_through < review:
            end = month_end(self.marked_through, 3)
            opening = self._after_trades(self.marked_through, self.positions)
            if not opening or end > review:
                break
            if any((k, end) not in rates or rates[k, end].published > review for k in opening):
                break
            gains = {k: amount * rates[k, end].fraction for k, amount in opening.items()}
            marked = {k: amount + gains[k] for k, amount in opening.items()}
            if self.keep_ledger:
                self.outcomes[end] = dict(opening=opening, gains=gains, marked=marked, observed_on=review,
                                          sources={k: rates[k, end] for k in opening})
            self.positions = {k: amount for k, amount in marked.items() if amount > 0}
            self.marked_through = end
            if end in self.sales:
                self._after_trades(end, self.positions, settle=True)

    def reconcile(self, day: date) -> tuple[dict, list[dict]]:
        """Report realized results by economic quarter, independent of the decision log."""
        buys = self.purchases.get(day, {})
        sales = self.sales.get(day, {})
        contribution = fsum(buys.values()) - fsum(sales.values())
        record = dict(status="unobserved", observed_on=None, opening_invested_usd=None,
                      portfolio_gains_usd=None, new_contributions_usd=contribution,
                      closing_invested_usd=None, difference_usd=None)
        if day not in self.outcomes:
            return record, []
        outcome = self.outcomes[day]
        opening, gains = outcome["opening"], outcome["gains"]
        closing = self._after_trades(day, outcome["marked"])
        actual = fsum(closing.values())
        expected = fsum(opening.values()) + fsum(gains.values()) + contribution
        if not isclose(actual, expected, abs_tol=1e-8, rel_tol=1e-12):
            raise RuntimeError(f"Investment ledger failed to reconcile on {day}.")
        record.update(status="verified", observed_on=outcome["observed_on"],
                      opening_invested_usd=fsum(opening.values()), portfolio_gains_usd=fsum(gains.values()),
                      closing_invested_usd=actual, difference_usd=actual - expected)
        details = []
        for key in sorted(set(opening) | set(closing)):
            source = outcome["sources"].get(key)
            details.append(dict(series_id=key[0], class_id=key[1], opening_usd=opening.get(key, 0.0),
                                return_fraction=source.fraction if source else None,
                                last_release=source.published if source else None,
                                monthly_accessions=source.accessions if source else None,
                                gain_usd=gains.get(key, 0.0), purchase_usd=buys.get(key, 0.0),
                                closing_usd=closing.get(key, 0.0)))
        return record, details
