"""Selected columns from SEC N-PORT dictionary sections 5.1, 5.3, 5.7, 5.10 and 5.11."""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import duckdb

from .versions import history_inputs

DATABASE = "dilute.duckdb"

# Keep source column names and one row per original SEC record. Identifiers are
# text, including numeric-looking keys, CUSIPs and class IDs with leading zeros.
TABLES = {
    "SUBMISSION": (
        "ACCESSION_NUMBER", "FILING_DATE", "FILE_NUM", "SUB_TYPE",
        "REPORT_ENDING_PERIOD", "REPORT_DATE", "IS_LAST_FILING",
    ),
    "FUND_REPORTED_INFO": (
        "ACCESSION_NUMBER", "SERIES_NAME", "SERIES_ID", "SERIES_LEI",
        "TOTAL_ASSETS", "TOTAL_LIABILITIES", "NET_ASSETS", "CASH_NOT_RPTD_IN_C_OR_D",
    ),
    "FUND_REPORTED_HOLDING": (
        "ACCESSION_NUMBER", "HOLDING_ID", "ISSUER_NAME", "ISSUER_LEI",
        "ISSUER_TITLE", "ISSUER_CUSIP", "BALANCE", "UNIT", "CURRENCY_CODE",
        "CURRENCY_VALUE", "EXCHANGE_RATE", "PERCENTAGE", "PAYOFF_PROFILE",
        "ASSET_CAT", "ISSUER_TYPE", "INVESTMENT_COUNTRY", "IS_RESTRICTED_SECURITY",
        "DERIVATIVE_CAT",
    ),
    "IDENTIFIERS": (
        "HOLDING_ID", "IDENTIFIERS_ID", "IDENTIFIER_ISIN", "IDENTIFIER_TICKER",
        "OTHER_IDENTIFIER", "OTHER_IDENTIFIER_DESC",
    ),
    "MONTHLY_TOTAL_RETURN": (
        "ACCESSION_NUMBER", "MONTHLY_TOTAL_RETURN_ID", "CLASS_ID",
        "MONTHLY_TOTAL_RETURN1", "MONTHLY_TOTAL_RETURN2", "MONTHLY_TOTAL_RETURN3",
    ),
}

DATES = {"FILING_DATE", "REPORT_ENDING_PERIOD", "REPORT_DATE"}
DECIMALS = {
    "TOTAL_ASSETS", "TOTAL_LIABILITIES", "NET_ASSETS", "CASH_NOT_RPTD_IN_C_OR_D",
    "BALANCE", "CURRENCY_VALUE", "EXCHANGE_RATE", "PERCENTAGE",
    "MONTHLY_TOTAL_RETURN1", "MONTHLY_TOTAL_RETURN2", "MONTHLY_TOTAL_RETURN3",
}


def connect(directory: Path, *, database=":memory:", read_only=False) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(database, read_only=read_only, config={
        "temp_directory": str(directory / ".duckdb_tmp"),
        "threads": 2,
        "memory_limit": "512MB",
        "preserve_insertion_order": False,
    })


@contextmanager
def open_history(root: Path) -> Generator[duckdb.DuckDBPyConnection, None, None]:
    """Open the project's history for queries, with scratch files beside it."""
    folder = root / "processed"
    with connect(folder, database=str(folder / DATABASE), read_only=True) as db:
        versioned = db.execute("""
            SELECT count(*) FROM duckdb_tables() WHERE table_name='history_version'
        """).fetchall()[0][0]
        saved = db.execute("SELECT fingerprint FROM history_version").fetchone() if versioned else None
        if not saved or saved[0] != history_inputs(root, TABLES):
            raise ValueError("History is out of date. Run python -m src.cli data history before querying.")
        yield db


def convert_table(db: duckdb.DuckDBPyConnection, table: str, source: Path, output: Path) -> int:
    with source.open("rb") as stream:
        header = stream.readline().decode("utf-8-sig").rstrip("\r\n").upper().split("\t")
    missing = set(TABLES[table]).difference(header)
    if missing:
        raise ValueError(f"{table} missing columns: {', '.join(sorted(missing))}")
    if len(set(header)) != len(header):
        raise ValueError(f"{table} has duplicate column names")

    # Disable inference so IDs, empty fields, literal NA tickers and decimal
    # precision are handled consistently, even in a header-only member.
    types = {name: "DECIMAL(36,12)" if name in DECIMALS else "VARCHAR" for name in header}
    select = ", ".join(
        f"strptime({name}, ['%d-%b-%Y', '%Y-%m-%d'])::DATE AS {name}"
        if name in DATES else name
        for name in TABLES[table]
    )
    # DuckDB scans in vectors and writes bounded row groups without loading a
    # quarter into a DataFrame. SEC TSVs use literal quotes in free text.
    result = db.execute(f"""
        COPY (
            SELECT {select}
            FROM read_csv(?, columns = ?, auto_detect = false, header = true,
                          delim = '\t', quote = '', escape = '', parallel = false)
        ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 65536)
    """, [str(source), types, str(output)])
    return result.fetchall()[0][0]
