"""Screen dated SEC share classes and N-PORT portfolios by filing quarter."""

import csv
from collections import Counter
from datetime import date
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import duckdb
import pandas as pd

from .common import available_periods, quarter_end, read_sql, write_csv
from .eligibility import CATEGORY_PATTERNS, CSV_RELEASES, candidates, categories, clean, screen
from .history import load_release_dates
from .nport import connect
from .versions import record_screen, screen_inputs

QUERY = read_sql("screen.sql")
TAGS = tuple(CATEGORY_PATTERNS)
DETAIL = (
    "period", "as_of", "snapshot_date", "ticker", "series_id", "class_id", "status",
    "reason", "etf_evidence", *TAGS, "series_name", "class_name", "entity_name",
    "filing_name", "accession", "filing_date", "report_date", "net_assets", "positions",
    "missing_values", "short_positions", "unsupported_derivatives", "direct_pct",
    "us_pct", "nested_pct", "other_pct", "futures_pct",
)
SUMMARY = (
    "period", "as_of", "snapshot_date", "status", "candidates", "eligible_tickers",
    "eligible_series", "excluded", *TAGS, "uncategorized", "gap_reason",
)


def load_classes(path: Path) -> list[dict]:
    columns = {
        "Series ID": "series_id", "Class ID": "class_id", "Class Ticker": "ticker",
        "Series Name": "series_name", "Class Name": "class_name", "Entity Name": "entity_name",
    }
    records = []
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not set(columns).issubset(reader.fieldnames or ()):
            raise ValueError(f"Missing series/class columns in {path}")
        for row in reader:
            record = {key: clean(row[col]) for col, key in columns.items()}
            for key in ("series_id", "class_id", "ticker"):
                record[key] = record[key].upper()
            identity = tuple(record.values())
            if identity not in seen:
                records.append(record)
                seen.add(identity)
    if not records:
        raise ValueError(f"No classes in {path}")
    return records


def load_futures(db, archive: Path) -> None:
    # The small contract table stays in the ZIP. A low market value alone
    # cannot establish the notional exposure of an unverified future.
    member = "FUT_FWD_NONFOREIGNCUR_CONTRACT.TSV"
    contracts = pd.DataFrame(columns=["HOLDING_ID", "PAYOFF_PROFILE", "NOTIONAL_AMOUNT", "CURRENCY_CODE"])
    if archive.is_file():
        with ZipFile(archive) as z:
            matches = [n for n in z.namelist() if Path(n).name.upper() == member]
            if len(matches) == 1:
                with z.open(matches[0]) as source:
                    contracts = pd.read_csv(source, sep="\t", dtype=object, keep_default_na=False)
    db.register("contracts", contracts)
    db.execute("""
        CREATE TEMP TABLE futures AS
        SELECT cast(HOLDING_ID AS VARCHAR) AS HOLDING_ID,
               count(*) = 1 AND bool_and(upper(PAYOFF_PROFILE::VARCHAR) = 'LONG'
                   AND CURRENCY_CODE = 'USD' AND try_cast(NOTIONAL_AMOUNT AS DOUBLE) > 0
                   AND isfinite(try_cast(NOTIONAL_AMOUNT AS DOUBLE))) AS valid_long,
               max(try_cast(NOTIONAL_AMOUNT AS DOUBLE)) AS notional
        FROM contracts GROUP BY 1
    """)


def read_filings(root: Path, period: str, cutoff: date, output: Path) -> list[dict]:
    folder = root / "processed" / "nport" / period
    if not (folder / "summary.json").exists():
        raise ValueError(f"No completed Step 5 output for {period}")
    with connect(output) as db:
        for table in ("SUBMISSION", "FUND_REPORTED_INFO", "FUND_REPORTED_HOLDING", "MONTHLY_TOTAL_RETURN"):
            db.read_parquet(str(folder / f"{table}.parquet")).create_view(table)
        load_futures(db, root / "sec" / "nport" / f"{period}.zip")
        load_release_dates(db, root / "sec/public_releases.csv")
        db.execute(read_sql("rules.sql"))
        result = db.execute(QUERY, [cutoff])
        keys = [column[0].lower() for column in result.description]
        filings = [dict(zip(keys, row, strict=True)) for row in result.fetchall()]
    if not filings:
        raise ValueError("No public N-PORT filings by the cutoff")
    for row in filings:
        row["series_id"] = clean(row["series_id"]).upper()
    return filings


def evaluate(records, filings, dates):
    rows = []
    for record, filing, evidence, reason in candidates(records, filings):
        names = " ".join([record["series_name"], record["class_name"], filing.get("filing_name") or ""])
        if not reason:
            reason = screen(names, filing)
        row = {**dates, **record, **filing, **categories(names), "etf_evidence": evidence,
               "status": "excluded" if reason else "eligible", "reason": reason}
        row.pop("class_ids", None)
        rows.append(row)
    if not rows:
        raise ValueError("No ETF candidates found")
    return sorted(rows, key=lambda r: (r["ticker"], r["series_id"], r["class_id"], r.get("accession", "")))


def summarize(rows):
    passed = {r["ticker"]: r for r in rows if r["status"] == "eligible"}
    return {
        "status": "complete", "candidates": len(rows),
        "eligible_tickers": len(passed),
        "eligible_series": len({r["series_id"] for r in passed.values()}),
        "excluded": sum(r["status"] == "excluded" for r in rows),
        **{tag: sum(bool(r[tag]) for r in passed.values()) for tag in TAGS},
        "uncategorized": sum(not any(r[tag] for tag in TAGS) for r in passed.values()),
    }


def build(root: Path, period: str | None = None) -> int:
    periods = [period] if period else available_periods(root)
    if not periods:
        raise ValueError("No N-PORT quarters found. Run Steps 4 and 5 first.")
    # A processed-only copy supports historical queries but cannot rebuild
    # the screen. Leave its existing reports intact if the source is absent.
    class_dir = root / "sec/series_class"
    if not any(class_dir.glob("*.csv")):
        raise ValueError(f"No SEC class files in {class_dir}. Collect the sources before screening.")
    output = root / "processed/universe"
    output.mkdir(parents=True, exist_ok=True)
    summaries, exclusions = [], []
    cached_date = None
    suffix = f"-{period}" if period else ""
    for quarter in periods:
        cutoff = quarter_end(quarter)
        snapshot = max((d for d in CSV_RELEASES if d <= cutoff), default=None)
        dates = dict(period=quarter, as_of=cutoff, snapshot_date=snapshot)
        print(f"Screening {quarter} with {snapshot} classes", flush=True)
        record_screen(root, quarter, "running")
        try:
            inputs = screen_inputs(root, quarter)
            if not snapshot or (cutoff - snapshot).days > 400:
                raise ValueError("No recent dated SEC CSV. Check publication dates in CSV_RELEASES.")
            if cached_date != snapshot:
                records = load_classes(class_dir / f"{snapshot.year}.csv")
                cached_date = snapshot
            filings = read_filings(root, quarter, cutoff, output)
            rows = evaluate(records, filings, dates)
            if inputs != screen_inputs(root, quarter):
                raise ValueError("Screen inputs changed during processing. Retry the quarter.")
            write_csv(output / f"{quarter}.csv", DETAIL, rows)
            summary = {**dates, **summarize(rows)}
            counts = Counter(r["reason"] for r in rows if r["reason"])
            exclusions.extend(dict(period=quarter, reason=k, count=v) for k, v in counts.most_common())
            record_screen(root, quarter, "complete")
            print(f"  {summary['eligible_tickers']} tickers, {summary['excluded']} exclusions")
        except (OSError, BadZipFile, ValueError, duckdb.Error, csv.Error) as exc:
            record_screen(root, quarter, "gap", str(exc))
            summary = {**dates, "status": "gap", "gap_reason": str(exc)}
            print(f"  Gap - {exc}")
        summaries.append(summary)
        write_csv(output / f"summary{suffix}.csv", SUMMARY, summaries)
        write_csv(output / f"exclusions{suffix}.csv", ("period", "reason", "count"), exclusions)
    print(f"Reports saved under {output}")
    return int(any(row["status"] == "gap" for row in summaries))
