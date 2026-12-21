"""Trace an N-PORT accession to its fund and individual holdings."""

from pathlib import Path

from .nport import connect


def trace(
    folder: Path, accession: str | None = None, limit: int = 10, holding_id: str | None = None
) -> None:
    if not (folder / "summary.json").is_file():
        raise ValueError(f"No completed quarter at {folder}. Run python -m src.cli data process first.")
    if limit < 1:
        raise ValueError("The holding limit must be positive.")
    if holding_id is not None and not accession:
        raise ValueError("Use --accession with --holding-id.")

    with connect(folder) as db:
        for table in ("SUBMISSION", "FUND_REPORTED_INFO", "FUND_REPORTED_HOLDING", "IDENTIFIERS"):
            db.read_parquet(str(folder / f"{table}.parquet")).create_view(table)

        fund = db.execute("""
            SELECT ACCESSION_NUMBER, SERIES_ID, SERIES_NAME, REPORT_DATE, FILING_DATE, NET_ASSETS
            FROM SUBMISSION JOIN FUND_REPORTED_INFO USING (ACCESSION_NUMBER)
            WHERE (? IS NULL OR ACCESSION_NUMBER = ?)
              AND NET_ASSETS IS NOT NULL
              AND ACCESSION_NUMBER IN (SELECT ACCESSION_NUMBER FROM FUND_REPORTED_HOLDING)
            ORDER BY ACCESSION_NUMBER LIMIT 1
        """, [accession, accession]).fetchone()
        if fund is None:
            raise ValueError(
                f"No filing with net assets and holdings for {accession or 'any accession'} "
                f"in {folder.name}."
            )
        number, series_id, name, report_date, filing_date, assets = fund

        # Count positions before looking up identifiers. Different identifiers
        # for the same holding must never duplicate its reported value.
        holdings = db.execute("""
            WITH sample AS (
                SELECT HOLDING_ID, ISSUER_NAME, ISSUER_CUSIP, CURRENCY_CODE, CURRENCY_VALUE,
                       PERCENTAGE, count(*) OVER () AS total
                FROM FUND_REPORTED_HOLDING WHERE ACCESSION_NUMBER = ?
                QUALIFY (? IS NULL OR HOLDING_ID = ?)
                ORDER BY HOLDING_ID LIMIT ?
            )
            SELECT total, HOLDING_ID, ISSUER_NAME, ISSUER_CUSIP, CURRENCY_CODE, CURRENCY_VALUE,
                   PERCENTAGE, string_agg(DISTINCT IDENTIFIER_TICKER, ', ' ORDER BY IDENTIFIER_TICKER)
            FROM sample LEFT JOIN IDENTIFIERS USING (HOLDING_ID)
            GROUP BY ALL ORDER BY HOLDING_ID
        """, [number, holding_id, holding_id, limit]).fetchall()
        if not holdings:
            raise ValueError(f"No holding {holding_id} for accession {number}.")

    print(f"Accession: {number}")
    print(f"Fund: {name} ({series_id})")
    print(f"Report date: {report_date}   Filing date: {filing_date}")
    print(f"Net assets: {assets:,.2f}")
    print(f"Holdings: {len(holdings)} shown of {holdings[0][0]:,}")
    print("Holding ID | Issuer | CUSIP | Currency | Value | % of net assets | Ticker")
    for row in holdings:
        print(" | ".join(str(item) if item is not None else "-" for item in row[1:]))
