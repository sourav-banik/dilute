"""Resolve dated ETF filings and validate company positions before optimization."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from .matrix import Balances, ExposureMatrix, build_weight_matrix, portfolio_exposure


@dataclass(frozen=True)
class Filing:
    accession: str
    holdings_date: date
    released: date


@dataclass(frozen=True)
class DatedMatrix(ExposureMatrix):
    """Retain the actual public filing selected for each ETF column."""

    filings: dict[str, Filing]


def dated_matrix(positions: pd.DataFrame, funds: pd.DataFrame) -> DatedMatrix:
    matrix = build_weight_matrix(positions)
    columns = ["ticker", "accession_number", "holdings_date", "public_release_date"]
    filings = {ticker: Filing(accession, held.date(), public.date())
               for ticker, accession, held, public in funds[columns].itertuples(index=False, name=None)}
    return DatedMatrix(matrix.weights, matrix.companies, matrix.tickers, filings)


def load_weight_matrix(db, analysis_date: date, tickers: Iterable[str]) -> ExposureMatrix:
    """Select the validated filings public on the requested date, independent of returns."""
    matrix, _ = _load_matrix(db, analysis_date, tickers, display=False)
    return matrix


def exposure_report(
    db, analysis_date: date, balances: Balances
) -> tuple[pd.DataFrame, list[str]]:
    """Inspect direct stocks in existing holdings without expanding the optimization universe."""
    held = [symbol for symbol, value in balances.items() if value]
    matrix, notes = _load_matrix(db, analysis_date, held, display=True)
    return portfolio_exposure(matrix, balances), notes


def _load_matrix(
    db, analysis_date: date, tickers: Iterable[str], *, display: bool
) -> tuple[ExposureMatrix, list[str]]:
    requested = sorted(set(tickers))
    if not requested:
        raise ValueError("Select at least one ETF.")

    # Preserve all dated identifier evidence during matching. Restrict the
    # Parquet scan to the archives that supply that day's screened portfolios.
    periods = [row[0] for row in db.execute(
        "SELECT DISTINCT archive_period FROM screened_as_of(?)", [analysis_date]
    ).fetchall()]
    if not periods:
        raise ValueError(f"No eligible ETF screen available on {analysis_date}.")
    # A directory may list multiple registrations for a ticker. For inspection
    # only, require the exact class in the public filing before resolving a tie.
    candidates = db.execute("""
        SELECT s.ticker, s.accession_number, s.class_id, s.screen_status, s.screen_reason,
               s.holdings_date, s.public_release_date, s.unsupported_derivatives,
               coalesce(s.etf_evidence IN ('class_name', 'single_class_series')
                   AND s.short_positions = 0 AND s.missing_values = 0, false) AS inspectable
        FROM screened_as_of(?) s
        WHERE s.ticker IN (SELECT unnest(?))
          AND (s.screen_status = 'eligible' OR EXISTS (
              SELECT 1 FROM monthly_total_return r
              WHERE r.archive_period IN (SELECT unnest(?))
                AND r.archive_period = s.archive_period AND r.accession_number = s.accession_number
                AND r.class_id = s.class_id
          ))
        ORDER BY s.ticker
    """, [analysis_date, requested, periods]).df().rename(columns=str.lower)
    missing = set(requested).difference(candidates["ticker"])
    if missing:
        raise ValueError(f"No eligible filing on {analysis_date} for: {', '.join(sorted(missing))}")
    duplicate = candidates.loc[candidates["ticker"].duplicated(), "ticker"]
    if not duplicate.empty:
        raise ValueError(f"Ambiguous ETF ticker mapping on {analysis_date}: {', '.join(duplicate.unique())}")

    extras, notes = [], []
    for row in candidates.itertuples():
        if row.screen_status == "eligible":
            continue
        if not display or not row.inspectable or row.screen_reason not in (
            "ambiguous_ticker_mapping", "unmeasured_derivatives"
        ):
            raise ValueError(f"{row.ticker} excluded on {analysis_date} ({row.screen_reason})")
        extras.append(row.accession_number)
        reason = ("multiple ticker registrations" if row.screen_reason == "ambiguous_ticker_mapping"
                  else "unmeasured derivatives")
        notes.append(f"{row.ticker} ({row.class_id}, holdings {row.holdings_date:%Y-%m-%d}) "
                     f"excluded from optimization due to {reason}. "
                     f"Unmeasured derivative positions: {row.unsupported_derivatives}.")

    funds = db.execute("""
        SELECT ticker, accession_number, class_id, holdings_error, positions, stock_weight_pct
        FROM assessed_holdings_as_of(?, ?, ?)
        WHERE ticker IN (SELECT unnest(?))
    """, [analysis_date, periods, extras or None, requested]).df().rename(columns=str.lower)
    # Match the confirmed class as well as the accession when the same series
    # has several candidate share classes in the directory.
    keys = ["ticker", "accession_number", "class_id"]
    funds = candidates[[*keys, "holdings_date", "public_release_date"]].merge(
        funds, on=keys, validate="one_to_one"
    )
    if len(funds) != len(requested):
        raise ValueError(f"Could not verify every selected filing on {analysis_date}.")
    excluded = funds[funds["holdings_error"].notna()]
    if not excluded.empty:
        reasons = ", ".join(f"{r.ticker} ({r.holdings_error})" for r in excluded.itertuples())
        raise ValueError(f"ETF validation failed on {analysis_date}: {reasons}")

    holdings = load_company_positions(db, analysis_date, funds, periods, extras or None)
    return dated_matrix(holdings, funds), notes


def load_company_positions(
    db, analysis_date: date, funds: pd.DataFrame, periods: list[str],
    display_accessions: list[str] | None = None,
) -> pd.DataFrame:
    """Return company rows for the supplied dated ETF classes, including unheld funds."""
    positions = db.execute("""
        SELECT accession_number, company_id, company_name, is_uncertain, weight_pct, position_count
        FROM company_exposures_as_of(?, NULL, ?, ?)
        WHERE accession_number IN (SELECT unnest(?))
        ORDER BY accession_number, company_id
    """, [analysis_date, periods, display_accessions, funds["accession_number"].unique().tolist()]).df()
    positions = positions.rename(columns=str.lower)
    # ETF classes can share a filing. Each ticker gets the full portfolio of
    # that filing and is then scaled only by the investor's own class balance.
    holdings = funds[["ticker", "accession_number"]].merge(positions, how="left", on="accession_number")

    # A partial left join must never turn an absent holding into zero exposure.
    totals = holdings.groupby("ticker")[["position_count", "weight_pct"]].sum().reindex(funds["ticker"])
    complete = (
        (totals["position_count"].to_numpy() == funds["positions"].to_numpy())
        & np.isclose(totals["weight_pct"], funds["stock_weight_pct"], atol=1e-8, rtol=0)
    )
    if not complete.all():
        raise ValueError("Incomplete company positions for: " + ", ".join(funds.loc[~complete, "ticker"]))
    return holdings


def screened_funds(db, day: date) -> tuple[pd.DataFrame, list[str]]:
    """Return all screened classes with final validation, independent of future returns."""
    periods = [row[0] for row in db.execute(
        "SELECT DISTINCT archive_period FROM eligible_as_of(?)", [day]
    ).fetchall()]
    if not periods:
        raise ValueError(f"No eligible ETF screen available on {day}.")
    screened = db.execute("""
        SELECT ticker, series_id, class_id, accession_number, archive_period,
               holdings_date, public_release_date, positions, stock_weight_pct,
               optimization_eligible, optimization_exclusion
        FROM validated_as_of(?, ?) ORDER BY ticker, series_id, class_id
    """, [day, periods]).df().rename(columns=str.lower)
    return screened, periods
