"""Portfolio checks independent of monthly return availability."""

from pathlib import Path

from .common import write_csv
from .nport import open_history

KEY = ("archive_period", "decision_date", "ticker", "series_id", "class_id", "accession_number")
MEASURES = (
    "positions", "uncertain_positions", "uncertain_weight_pct", "stock_weight_pct",
    "weight_mismatches", "max_weight_difference_pp", "direct_pct", "us_pct",
    "nested_pct", "other_pct", "futures_pct", "optimization_eligible", "optimization_exclusion",
)
DETAIL = (*KEY, *MEASURES)
SUMMARY = ("archive_period", "decision_date", "status", "eligible_classes",
           "optimization_eligible", "excluded", "classes_with_mismatches", "gap_reason")


def publish(root: Path, period: str | None, rows: list[dict], coverage: list[dict]) -> None:
    output = root / "processed/validation"
    output.mkdir(parents=True, exist_ok=True)
    suffix = f"-{period}" if period else ""
    summaries: dict[str, dict] = {r["archive_period"]: {k: r.get(k) for k in SUMMARY} for r in coverage}
    for summary in summaries.values():
        if summary["status"] == "complete":
            summary.update(eligible_classes=0, optimization_eligible=0, excluded=0, classes_with_mismatches=0)
    for row in rows:
        summary = summaries[row["archive_period"]]
        summary["eligible_classes"] += 1
        summary["optimization_eligible" if row["optimization_eligible"] else "excluded"] += 1
        summary["classes_with_mismatches"] += bool(row["weight_mismatches"])
    details = ({k: r[k] for k in DETAIL} for r in rows)
    write_csv(output / f"classes{suffix}.csv", DETAIL, details)
    write_csv(output / f"summary{suffix}.csv", SUMMARY, summaries.values())


def build(root: Path, period: str | None = None) -> int:
    rows, coverage = [], []
    with open_history(root) as db:
        periods = db.execute("""
            SELECT archive_period, quarter_end, gap_reason, has_screen FROM periods
            WHERE ? IS NULL OR archive_period = ? ORDER BY quarter_end
        """, [period, period]).fetchall()
        if not periods:
            raise ValueError("No matching decision quarter")
        for key, cutoff, gap, screened in periods:
            summary = dict(archive_period=key, decision_date=cutoff)
            if gap or not screened:
                reason = gap or "Missing ETF screen"
                coverage.append(dict(summary, status="gap", gap_reason=reason))
                print(f"{key} - {reason}", flush=True)
                continue
            result = db.execute("""
                SELECT *, screen_date AS decision_date FROM validated_as_of(?, [?])
                WHERE screen_date = ? ORDER BY ticker, series_id, class_id
            """, [cutoff, key, cutoff])
            names = [col[0].lower() for col in result.description]
            group = [dict(zip(names, row, strict=True)) for row in result.fetchall()]
            rows.extend(group)
            coverage.append(dict(summary, status="complete"))
            passed = sum(r["optimization_eligible"] for r in group)
            print(f"{key} - {passed}/{len(group)} classes eligible for optimization", flush=True)
    publish(root, period, rows, coverage)
    return int(any(r["status"] == "gap" for r in coverage))
