"""Display the dated issuer exposures of an existing portfolio."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb

from ..data import nport
from .filings import exposure_report


def show_exposure(root: Path, analysis_date: date, holdings: dict[str, Decimal]) -> None:
    try:
        with nport.open_history(root) as db:
            result, notes = exposure_report(db, analysis_date, holdings)
    except duckdb.Error as exc:
        raise ValueError(f"Could not read the filing history: {exc}") from exc

    if notes:
        print("Direct stock exposure only. Derivatives are excluded from company weights.")
        for note in notes:
            print(note)
    show_companies(result.sort_values("weight", ascending=False, kind="stable"))


def show_companies(result) -> None:
    print("Company ID | Reported name | Exposure USD | Portfolio weight | Match")
    for row in result.itertuples():
        match = "uncertain" if getattr(row, "is_uncertain", False) else "reported LEI"
        if not hasattr(row, "is_uncertain"):
            match = "unknown"
        name = getattr(row, "company_name", "")
        print(f"{row.Index} | {name} | ${row.exposure_usd:,.2f} | {row.weight:.4%} | {match}")
