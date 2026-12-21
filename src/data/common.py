"""Data directory, filing periods and CSV output shared by the data commands."""

import csv
import re
from calendar import monthrange
from datetime import date
from pathlib import Path

# Resolve from the module so a different working directory cannot select a
# different database. Explicit --data-dir paths keep their usual CLI meaning.
DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
SQL_DIR = Path(__file__).resolve().parent / "sql"
PERIOD = re.compile(r"20[0-9]{2}Q[1-4]")


def read_sql(filename: str) -> str:
    return (SQL_DIR / filename).read_text(encoding="utf-8")


def quarter_end(period: str) -> date:
    year, month = int(period[:4]), int(period[-1]) * 3
    return date(year, month, monthrange(year, month)[1])


def available_periods(root: Path) -> list[str]:
    # Processed quarters remain queryable when the source archives are offline.
    # Include manifest-only periods as well so missing quarters are reported.
    periods = {p.name for p in (root / "processed/nport").glob("20??Q?") if p.is_dir()}
    manifest = root / "sec/manifest.csv"
    if manifest.is_file():
        with manifest.open(encoding="utf-8-sig", newline="") as source:
            periods.update(row["period"] for row in csv.DictReader(source) if row["dataset"] == "nport")
    return sorted(p for p in periods if PERIOD.fullmatch(p))


def write_csv(path: Path, columns, rows) -> None:
    """Publish only complete CSVs, keeping the previous file if writing fails."""
    pending = path.with_suffix(".csv.tmp")
    with pending.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    pending.replace(path)
