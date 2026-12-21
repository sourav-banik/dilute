"""Track the inputs of a screen and the live files behind DuckDB views."""

import csv
import json
from hashlib import sha256
from pathlib import Path

from .common import SQL_DIR, available_periods
from .eligibility import LIMITS


def digest(path: Path) -> str | None:
    return sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def screen_inputs(root: Path, period: str) -> dict:
    return {
        "quarter": digest(root / f"processed/nport/{period}/summary.json"),
        "releases": digest(root / "sec/public_releases.csv"),
        "rules": digest(SQL_DIR / "rules.sql"),
        "screen": digest(SQL_DIR / "screen.sql"),
        "limits": LIMITS,
    }


def record_screen(root: Path, period: str, status: str, reason: str = "") -> None:
    folder = root / "processed/universe"
    marker = folder / f"{period}.json"
    state: dict = dict(status=status, reason=reason)
    if status == "complete":
        state.update(screen_inputs(root, period), detail=digest(folder / f"{period}.csv"))
    pending = marker.with_suffix(".json.tmp")
    pending.write_text(json.dumps(state), encoding="utf-8")
    pending.replace(marker)


def screen_error(root: Path, period: str) -> str | None:
    folder = root / "processed/universe"
    marker = folder / f"{period}.json"
    if marker.is_file():
        state = json.loads(marker.read_text(encoding="utf-8"))
        if state.get("status") != "complete":
            return state.get("reason") or "Incomplete ETF screen"
        current = dict(screen_inputs(root, period), detail=digest(folder / f"{period}.csv"))
        if any(state.get(k) != value for k, value in current.items()):
            return "ETF screen or its inputs changed. Rerun universe."
    else:
        # Processed copies made before per-quarter markers used summary CSVs.
        reports = [folder / "summary.csv", folder / f"summary-{period}.csv"]
        for report in sorted((p for p in reports if p.is_file()),
                             key=lambda p: p.stat().st_mtime_ns, reverse=True):
            with report.open(encoding="utf-8-sig", newline="") as source:
                row = next((r for r in csv.DictReader(source) if r["period"] == period), None)
            if row:
                if row["status"] != "complete":
                    return row.get("gap_reason") or "Incomplete ETF screen"
                break
    return None


def history_inputs(root: Path, tables) -> str:
    # File metadata keeps the check cheap even with many GB of Parquet data.
    # Include the absolute root because DuckDB persists absolute view paths.
    processed = root / "processed"
    files = [root / "sec/public_releases.csv", processed / "universe/summary.csv"]
    for key in available_periods(root):
        folder = processed / "nport" / key
        files.append(folder / "summary.json")
        files.extend(folder / f"{table}.parquet" for table in tables)
        files.extend(processed / "universe" / name
                     for name in (f"{key}.csv", f"{key}.json", f"summary-{key}.csv"))
    stamps = []
    for path in files:
        try:
            stat = path.stat()
            stamps.append((str(path.relative_to(root)), stat.st_size, stat.st_mtime_ns))
        except FileNotFoundError:
            stamps.append(None)
    rules = [digest(SQL_DIR / f"{name}.sql") for name in ("rules", "screen", "history", "companies", "validation")]
    return sha256(json.dumps([str(root.resolve()), stamps, rules, LIMITS]).encode()).hexdigest()
