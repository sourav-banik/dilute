"""Shared portfolio and settings validation for Python and terminal callers."""

import csv
import re
from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TextIO

DECIMAL_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")


def parse_ticker(text: str) -> str:
    ticker = text.strip().upper() if isinstance(text, str) else ""
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]*", ticker):
        raise ValueError(f"Expected a ticker symbol, got {text!r}.")
    return ticker


def parse_eligible(tickers: Iterable[str]) -> tuple[str, ...]:
    """Normalize purchase symbols once, preserving the user's order."""
    if isinstance(tickers, str):
        tickers = (tickers,)
    return tuple(dict.fromkeys(map(parse_ticker, tickers)))


def parse_usd(text: str, field: str) -> Decimal:
    text = text.strip()
    if not DECIMAL_NUMBER.fullmatch(text):
        raise ValueError(f"{field} must be a dollar amount such as 3000.50.")
    amount = Decimal(text)
    if amount < 0:
        raise ValueError(f"{field} cannot be negative (received {text}).")
    try:
        dollars = amount.quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError(f"{field} is too large to represent in cents.") from exc
    if amount != dollars:
        raise ValueError(f"{field} must be a whole number of cents.")
    return dollars


def _csv_positions(source: TextIO):
    reader = csv.DictReader(source, strict=True)
    headers = reader.fieldnames or []
    if headers.count("ticker") != 1 or headers.count("value_usd") != 1:
        raise ValueError("Portfolio CSV must contain ticker and value_usd exactly once.")

    for row in reader:
        try:
            if None in row or None in row.values():
                raise ValueError("The number of fields does not match the CSV header.")
            yield parse_ticker(row["ticker"]), parse_usd(row["value_usd"], "value_usd")
        except ValueError as exc:
            raise ValueError(f"Portfolio CSV line {reader.line_num} - {exc}") from exc


def parse_date(text: str) -> date:
    try:
        result = date.fromisoformat(text)
        if result.isoformat() != text:
            raise ValueError
    except ValueError:
        raise ValueError("Analysis date must be a valid date in YYYY-MM-DD format.") from None
    return result


def parse_cap(text: str) -> Decimal:
    if DECIMAL_NUMBER.fullmatch(text.strip()):
        cap = Decimal(text)
        if 0 < cap <= 1:
            return cap
    raise ValueError("Company cap must be greater than 0 and at most 1 (0.10 for 10%).")


PortfolioInput = Mapping[str, Decimal | float | str] | str | Path | TextIO


def portfolio_balances(portfolio: PortfolioInput) -> dict[str, Decimal]:
    """Combine lots from a mapping, CSV path or open text stream, preserving cents."""
    if isinstance(portfolio, (str, Path)):
        with Path(portfolio).open(encoding="utf-8-sig", newline="") as source:
            return portfolio_balances(source)
    if isinstance(portfolio, Mapping):
        positions = ((parse_ticker(symbol), parse_usd(str(value), f"{symbol} value_usd"))
                     for symbol, value in portfolio.items())
    else:
        positions = _csv_positions(portfolio)

    holdings = {}
    for ticker, amount in positions:
        holdings[ticker] = holdings.get(ticker, Decimal(0)) + amount
    if not any(holdings.values()):
        raise ValueError("Portfolio must contain at least one positive position.")
    return holdings
