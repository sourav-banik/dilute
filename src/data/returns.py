"""Match N-PORT returns to ETF classes and report quarterly coverage."""

import re
from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
from math import prod
from pathlib import Path

import duckdb

from .common import read_sql, write_csv
from .nport import open_history
from .validation import KEY, MEASURES, publish

DECISION_SQL = read_sql("returns.sql")
MONTHS = tuple(f"month{i}_{field}" for i in range(1, 4) for field in ("end", "pct"))
RESULT = (*MONTHS, "missing_months", "return_status", "quarter_return_pct", "usable")
REPORTED = (*KEY, "holdings_date", "public_release_date", "version_number", *MEASURES,
            "holdings_usable", "class_rows", "return_id", *RESULT)
SOURCES = tuple(f"month{i}_{field}" for i in range(1, 4) for field in ("accession", "published"))
FORWARD = (*KEY, "holdings_usable", "optimization_eligible", "observed_through",
           "unpublished_months", *SOURCES, *RESULT)
COVERAGE = ("archive_period", "decision_date", "observed_through", "status", "eligible_classes",
            "usable_holdings", "complete_returns", "classes_missing_months", "missing_class",
            "ambiguous_class", "invalid_return", "usable_pairs", "usable_next_quarter",
            "no_public_report", "not_yet_observable", "gap_reason")


def month_end(day: date, offset: int) -> date:
    years, month = divmod(day.month - 1 + offset, 12)
    year = day.year + years
    return date(year, month + 1, monthrange(year, month + 1)[1])


def quarter(months, holdings_usable: bool, issue: str = "") -> dict:
    """Input and output returns are percentage points. Never impute a month."""
    if len(months) != 3 or any(month_end(months[0][0], i) != d for i, (d, _) in enumerate(months)):
        raise ValueError("Expected three consecutive month ends")
    result = {}
    missing = []
    for i, (day, value) in enumerate(months, 1):
        result[f"month{i}_end"] = day
        result[f"month{i}_pct"] = value
        if value is None:
            missing.append(day.strftime("%Y-%m"))
        elif value < -100:
            issue = issue or "invalid_return"
    if missing:
        issue = issue or "missing_month"
    total = None
    if not issue:
        with localcontext() as ctx:
            ctx.prec = 112  # up to three SEC DECIMAL(36,12) inputs
            total = prod(Decimal(100) + value for _, value in months) / 10000 - 100
            total = total.quantize(Decimal("0.000000000001"))
    return dict(result, missing_months=",".join(missing), return_status=issue or "complete",
                quarter_return_pct=total, usable=holdings_usable and not issue)


def reported_returns(db, period: str, cutoff: date) -> list[dict]:
    db.execute("CREATE OR REPLACE TEMP TABLE cohort AS " + DECISION_SQL,
               {"cutoff": cutoff, "period": period})
    result = db.execute("FROM cohort ORDER BY ticker, series_id, class_id")
    fields = [c[0].lower() for c in result.description]
    rows = []
    for values in result.fetchall():
        row = dict(zip(fields, values, strict=True))
        months = [(month_end(row["holdings_date"], i - 3), row.pop(f"m{i}")) for i in range(1, 4)]
        issue = ""
        if not row["class_rows"]:
            issue = "missing_class"
        elif row["class_rows"] > 1:
            issue = "ambiguous_class"
        row.update(quarter(months, row["holdings_usable"], issue))
        rows.append(row)
    return rows


def forward_returns(db, decisions: list[dict], through: date) -> list[dict]:
    """Realized next-quarter outcomes, kept separate from decision-time data."""
    if not decisions:
        return []
    cutoff = decisions[0]["decision_date"]
    target = [month_end(cutoff, i) for i in (1, 2, 3)]
    # A report ending in May can still supply March. Use the original series
    # and class, even when the ticker changes or the next screen drops the ETF.
    observations = db.execute("""
        SELECT f.series_id, c.class_id, f.holdings_date, f.accession_number,
               f.public_release_date, r.monthly_total_return1, r.monthly_total_return2,
               r.monthly_total_return3, r.class_id IS NULL
        FROM reports_as_of(?) f
        JOIN (SELECT DISTINCT series_id, class_id FROM cohort) c ON c.series_id = f.series_id
        LEFT JOIN monthly_total_return r ON r.archive_period = f.archive_period
          AND r.accession_number = f.accession_number AND r.class_id = c.class_id
        WHERE f.holdings_date > ? AND f.holdings_date <= ?
    """, [through, cutoff, month_end(cutoff, 5)]).fetchall()
    by_month = defaultdict(list)
    for sid, cid, end, accession, published, *values, absent in observations:
        for offset, value in enumerate(values, -2):
            day = month_end(end, offset)
            if day in target and day <= through:
                by_month[sid, cid, day].append((value, accession, published, absent))

    rows = []
    for decision in decisions:
        row = {k: decision[k] for k in (*KEY, "holdings_usable", "optimization_eligible")}
        row["observed_through"] = through
        months = []
        unpublished = []
        issue = ""
        for i, day in enumerate(target, 1):
            matches = by_month[row["series_id"], row["class_id"], day]
            if len(matches) > 1:
                issue = "ambiguous_month"
            value, source, published, absent = matches[0] if len(matches) == 1 else (None, None, None, False)
            if not matches and day <= through:
                unpublished.append(day.strftime("%Y-%m"))
            elif absent:
                issue = issue or "missing_class"
            row[f"month{i}_accession"] = source
            row[f"month{i}_published"] = published
            months.append((day, value))
        row["unpublished_months"] = ",".join(unpublished)
        if through < target[-1]:
            issue = "not_yet_observable"
        elif unpublished and not issue:
            issue = "no_public_report"
        row.update(quarter(months, row["holdings_usable"], issue))
        rows.append(row)
    return rows


def read_quarter(root: Path, key: str, cutoff: date, through: date):
    """Retry a failed compressed-file read once with a new, single-threaded reader."""
    for attempt in range(2):
        try:
            with open_history(root) as db:
                if attempt:
                    db.execute("SET threads = 1")
                rows = reported_returns(db, key, cutoff)
                return rows, forward_returns(db, rows, through), None
        except duckdb.Error as exc:
            message = str(exc)
            if not re.search(r"decompression (failure|error)|failed to read file .*\.parquet", message, re.I):
                raise
            if not attempt:
                print(f"{key} - {message}. Retrying with one thread.", flush=True)

    # An outcome may come from a later archive than the decision.
    source = re.search(r"[/\\](20[0-9]{2}Q[1-4])[/\\][^/\\]+\.parquet", message, re.I)
    target = f" --period {source[1]}" if source else ""
    return [], [], (f"{message}. Check with python -m src.cli data process --repair{target}"
                    " then rebuild history if files changed.")


def build(root: Path, period: str | None = None, through: date | None = None) -> int:
    output = root / "processed/returns"
    coverage, reported, forward = [], [], []
    with open_history(root) as db:
        latest = db.execute("SELECT max(quarter_end) FROM periods WHERE gap_reason IS NULL").fetchall()[0][0]
        periods = db.execute("""
            SELECT archive_period, quarter_end, gap_reason, has_screen FROM periods
            WHERE (? IS NULL OR archive_period = ?) AND (? IS NULL OR quarter_end <= ?)
            ORDER BY quarter_end
        """, [period, period, through, through]).fetchall()
    through = through or latest
    if not periods:
        raise ValueError("No decision quarter matches the period and observation cutoff")
    for key, cutoff, gap, has_screen in periods:
        summary = dict(archive_period=key, decision_date=cutoff, observed_through=through)
        if not gap and has_screen:
            rows, outcomes, gap = read_quarter(root, key, cutoff, through)
        if gap or not has_screen:
            coverage.append(dict(summary, status="gap", gap_reason=gap or "Missing ETF screen"))
            print(f"{key} - {coverage[-1]['gap_reason']}", flush=True)
            continue
        reported.extend(rows)
        forward.extend(outcomes)
        summary.update(
            status="complete", eligible_classes=len(rows),
            usable_holdings=sum(r["holdings_usable"] for r in rows),
            complete_returns=sum(r["return_status"] == "complete" for r in rows),
            classes_missing_months=sum(r["return_status"] == "missing_month" for r in rows),
            missing_class=sum(r["return_status"] == "missing_class" for r in rows),
            ambiguous_class=sum(r["return_status"] == "ambiguous_class" for r in rows),
            invalid_return=sum(r["return_status"] == "invalid_return" for r in rows),
            usable_pairs=sum(r["usable"] for r in rows),
            usable_next_quarter=sum(r["usable"] for r in outcomes),
            no_public_report=sum(r["return_status"] == "no_public_report" for r in outcomes),
            not_yet_observable=sum(r["return_status"] == "not_yet_observable" for r in outcomes),
        )
        coverage.append(summary)
        print(f"{key} - {summary['usable_pairs']}/{len(rows)} holdings and reported returns, "
              f"{summary['usable_next_quarter']} with next-quarter outcomes", flush=True)
    output.mkdir(parents=True, exist_ok=True)
    suffix = f"-{period}" if period else ""
    write_csv(output / f"quarterly{suffix}.csv", REPORTED, reported)
    write_csv(output / f"forward{suffix}.csv", FORWARD, forward)
    write_csv(output / f"coverage{suffix}.csv", COVERAGE, coverage)
    if through == latest:
        publish(root, period, reported, coverage)
    print(f"Reports saved under {output}")
    return int(any(row["status"] == "gap" for row in coverage))
