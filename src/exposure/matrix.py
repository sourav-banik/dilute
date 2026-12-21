"""Company exposures across ETF holdings, using fractions of each fund's NAV."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix

Balances = Mapping[str, Decimal | float]


@dataclass(frozen=True)
class ExposureMatrix:
    """Rows follow companies.index (company_id), columns follow tickers."""

    weights: csr_matrix
    companies: pd.DataFrame
    tickers: tuple[str, ...]


def build_weight_matrix(positions: pd.DataFrame) -> ExposureMatrix:
    """Build a sparse company-by-ETF matrix from one date's percentage-point weights."""
    required = {"company_id", "ticker", "weight_pct"}
    missing = required.difference(positions.columns)
    if missing:
        raise ValueError(f"Missing exposure columns: {', '.join(sorted(missing))}")
    if positions.empty:
        raise ValueError("No company positions available.")
    for key in ("company_id", "ticker"):
        if positions[key].isna().any() or positions[key].astype(str).str.strip().eq("").any():
            raise ValueError(f"Each company position needs a {key}.")

    percentages = pd.to_numeric(positions["weight_pct"], errors="coerce").to_numpy(dtype=float)
    if not np.isfinite(percentages).all() or (percentages < 0).any():
        raise ValueError("Company weight_pct must be finite and nonnegative.")

    # Repeated company/ticker pairs sum in CSR construction. An absent pair is
    # zero, while an absent ETF is a coverage error checked before multiplication.
    rows, ids = pd.factorize(positions["company_id"], sort=True)
    columns, symbols = pd.factorize(positions["ticker"], sort=True)
    weights = csr_matrix((percentages / 100, (rows, columns)), shape=(len(ids), len(symbols)))
    companies = pd.DataFrame(index=pd.Index(ids, name="company_id"))
    grouped = positions.groupby("company_id")
    if "company_name" in positions:
        companies["company_name"] = grouped["company_name"].first()
    if "is_uncertain" in positions:
        companies["is_uncertain"] = grouped["is_uncertain"].any()
    return ExposureMatrix(weights, companies, tuple(symbols))


def portfolio_exposure(matrix: ExposureMatrix, balances: Balances) -> pd.DataFrame:
    """Return company dollars and portfolio weights as fractions, in matrix row order."""
    amounts = {ticker: float(value) for ticker, value in balances.items()}
    if any(not np.isfinite(value) or value < 0 for value in amounts.values()):
        raise ValueError("ETF dollar balances must be finite and nonnegative.")
    missing = {ticker for ticker, value in amounts.items() if value > 0}.difference(matrix.tickers)
    if missing:
        raise ValueError(f"No company weights for held ETFs: {', '.join(sorted(missing))}")

    # Align by ticker even if the CSV and matrix use different orders. Funds
    # available for purchase but not yet held contribute zero dollars.
    dollars = np.array([amounts.get(ticker, 0.0) for ticker in matrix.tickers])
    total = dollars.sum()
    if not np.isfinite(total) or total <= 0:
        raise ValueError("Total invested portfolio value must be positive and finite.")
    result = matrix.companies.copy()
    result["exposure_usd"] = matrix.weights @ dollars
    result["weight"] = result["exposure_usd"] / total
    return result
