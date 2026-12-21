"""Build the DuckDB filing history or query a decision date."""

import csv
import json
from datetime import date
from pathlib import Path
from uuid import uuid4

from .common import available_periods, quarter_end, read_sql
from .eligibility import LIMITS
from .nport import DATABASE, TABLES, connect, open_history
from .versions import history_inputs, screen_error


def install_views(db) -> None:
    # Company exposures depend on the point-in-time filing views.
    db.execute(read_sql("rules.sql"))
    db.execute("CREATE MACRO weight_tolerance() AS {weight_tolerance}".format(**LIMITS))
    db.execute(read_sql("history.sql"))
    db.execute(read_sql("companies.sql"))
    db.execute(read_sql("validation.sql").format(**LIMITS))


def register_periods(db, root: Path) -> int:
    """Register only complete quarters, without copying large position tables."""
    processed = root / "processed"
    paths = {name: [] for name in TABLES}
    db.execute("""
        CREATE TABLE periods (
            archive_period VARCHAR PRIMARY KEY, quarter_end DATE,
            gap_reason VARCHAR, has_screen BOOLEAN
        )
    """)
    db.execute("""
        CREATE TABLE universe_history (
            archive_period VARCHAR, as_of DATE, snapshot_date DATE,
            ticker VARCHAR, series_id VARCHAR, class_id VARCHAR, accession_number VARCHAR,
            status VARCHAR, reason VARCHAR, market VARCHAR, size VARCHAR, style VARCHAR,
            sector VARCHAR, equal_weight VARCHAR, futures_pct DOUBLE,
            etf_evidence VARCHAR, unsupported_derivatives INTEGER, short_positions INTEGER,
            missing_values INTEGER
        )
    """)
    gaps = 0
    for period in available_periods(root):
        folder = processed / "nport" / period
        screen = processed / "universe" / f"{period}.csv"
        try:
            summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
            files = {name: folder / f"{name}.parquet" for name in TABLES}
            for name, path in files.items():
                if path.stat().st_size != summary["tables"][name]["bytes"]:
                    raise ValueError(f"{name} size differs from Step 5 summary")
        except (OSError, ValueError, KeyError) as exc:
            db.execute("INSERT INTO periods VALUES (?, ?, ?, false)", [period, quarter_end(period), str(exc)])
            print(f"{period} skipped - {exc}")
            gaps += 1
            continue
        # DuckDB persists these paths in the views. Rebuilding after a move
        # binds all tables to the selected data root, independent of the cwd.
        for name, path in files.items():
            paths[name].append(path.resolve().as_posix())
        try:
            error = screen_error(root, period)
        except (OSError, ValueError, KeyError, csv.Error) as exc:
            error = f"Cannot verify ETF screen: {exc}"
        if error:
            gaps += 1
            print(f"{period} ETF screen skipped - {error}")
        screened = screen.is_file() and not error
        db.execute("INSERT INTO periods VALUES (?, ?, ?, ?)", [period, quarter_end(period), error, screened])
        if screened:
            db.execute("""
                INSERT INTO universe_history
                SELECT period, as_of::DATE, snapshot_date::DATE, ticker, series_id,
                       class_id, accession, status, reason, market, size, style, sector, equal_weight,
                       futures_pct::DOUBLE, etf_evidence, unsupported_derivatives::INTEGER,
                       short_positions::INTEGER, missing_values::INTEGER
                FROM read_csv(?, header=true, all_varchar=true)
                WHERE period = ? AND as_of::DATE = ?
            """, [str(screen), period, quarter_end(period)])

    if not paths["SUBMISSION"]:
        raise ValueError("No complete N-PORT quarters. Run python -m src.cli data process first.")
    for name, files in paths.items():
        # Persist an explicit file list. A half-written new quarter must not
        # become visible through a wildcard while this database is in use.
        sources = ", ".join("'" + path.replace("'", "''") + "'" for path in files)
        db.execute(f"""
            CREATE VIEW {name} AS
            SELECT parse_path(filename)[-2] AS archive_period, * EXCLUDE (filename)
            FROM read_parquet([{sources}], filename=true)
        """)
    return gaps


def load_release_dates(db, path: Path) -> None:
    """An explicit blank release date means unknown and blocks decision use."""
    db.execute("CREATE TABLE release_dates (accession_number VARCHAR PRIMARY KEY, public_release_date DATE)")
    if not path.exists():
        return
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not {"accession_number", "public_release_date"}.issubset(reader.fieldnames or []):
            raise ValueError(f"{path} requires accession_number and public_release_date")
        rows = []
        for row in reader:
            accession = (row["accession_number"] or "").strip()
            if not accession:
                raise ValueError(f"{path} line {reader.line_num} has no accession number")
            release = (row["public_release_date"] or "").strip()
            rows.append((accession, date.fromisoformat(release) if release else None))
    if rows:
        db.executemany("INSERT INTO release_dates VALUES (?, ?)", rows)


def build(root: Path) -> int:
    folder = root / "processed"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / DATABASE
    pending = folder / f".history-{uuid4().hex}.duckdb"
    version = history_inputs(root, TABLES)
    try:
        with connect(folder, database=str(pending)) as db:
            gaps = register_periods(db, root)
            load_release_dates(db, root / "sec/public_releases.csv")
            install_views(db)
            periods, filings, amendments, excluded, distinct = db.execute("""
                SELECT count(DISTINCT archive_period), count(*), countif(is_amendment),
                       countif(exclusion_reason IS NOT NULL), count(DISTINCT accession_number)
                FROM filing_history
            """).fetchall()[0]
            if distinct != filings:
                raise ValueError("Missing or duplicate filing accession in processed data")
            if db.execute("SELECT count(*) FROM submission").fetchall()[0][0] != filings:
                raise ValueError("Filing history does not reconcile to submissions")
            if version != history_inputs(root, TABLES):
                raise ValueError("Inputs changed while building history. Retry the build.")
            db.execute("CREATE TABLE history_version AS SELECT ? AS fingerprint", [version])
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)
    print(f"{periods} quarters, {filings:,} filings including {amendments:,} amendments")
    print(f"{excluded:,} retained for audit only, {gaps} quarter gaps. Database: {target}")
    return int(bool(gaps))


def lookup(root: Path, cutoff: date, series_id: str | None) -> None:
    with open_history(root) as db:
        if not series_id:
            count = db.execute("SELECT count(*) FROM filings_as_of(?)", [cutoff]).fetchall()[0][0]
            print(f"{cutoff} - {count:,} series with public reports")
            return
        result = db.execute("""
            SELECT series_id, series_name, accession_number, holdings_date, filing_date,
                   public_release_date, release_basis, sub_type, version_number, net_assets
            FROM filings_as_of(?) WHERE series_id = ?
        """, [cutoff, series_id])
        row = result.fetchone()
        if row is None:
            print(f"No public filing for {series_id} as of {cutoff}")
            return
        for column, value in zip(result.description, row, strict=True):
            print(f"{column[0]}: {value}")
