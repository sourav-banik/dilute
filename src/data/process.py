"""Convert downloaded N-PORT releases to quarterly Parquet tables."""

import csv
import json
import shutil
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import duckdb

from .common import PERIOD
from .nport import TABLES, connect, convert_table


def verify_table(db, path: Path, expected_rows: int) -> None:
    # COUNT(*) alone can be answered from the footer. Hashing the entire row
    # forces DuckDB to decode every column in every compressed row group.
    rows, _ = db.execute(
        "SELECT count(*), bit_xor(hash(t)) FROM read_parquet(?) t", [str(path)]
    ).fetchone()
    if rows != expected_rows:
        raise ValueError(f"{path.name} has {rows} rows, expected {expected_rows}")


def reusable_tables(db, marker: Path, checksums: dict, repair: bool) -> dict:
    """Reuse tables from a completed conversion of the same archive contents."""
    if not marker.is_file():
        return {}
    previous = json.loads(marker.read_text(encoding="utf-8"))
    if previous["source_crc"] != checksums:
        return {}

    results = {}
    for name in TABLES:
        path = marker.parent / f"{name}.parquet"
        info = previous["tables"][name]
        if not path.is_file() or path.stat().st_size != info["bytes"]:
            continue
        if repair:
            try:
                verify_table(db, path, info["rows"])
            except (duckdb.OutOfMemoryException, duckdb.InterruptException):
                raise
            except (duckdb.Error, ValueError) as exc:
                print(f"{marker.parent.name} rebuilding {name} - {exc}", flush=True)
                continue
        results[name] = info
    return results


def process_archive(archive: Path, folder: Path, force: bool = False, repair: bool = False) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / "summary.json"
    with ZipFile(archive) as z, connect(folder) as db:
        # Check every required member before invalidating a completed quarter.
        members = {}
        for item in z.infolist():
            name = Path(item.filename)
            table = name.stem.upper()
            if name.suffix.lower() == ".tsv" and table in TABLES:
                if table in members:
                    raise ValueError(f"Duplicate {table}.tsv")
                members[table] = item
        missing = set(TABLES).difference(members)
        if missing:
            raise ValueError(f"Missing TSV tables: {', '.join(sorted(missing))}")

        checksums = {table: item.CRC for table, item in members.items()}
        results = {} if force else reusable_tables(db, marker, checksums, repair)
        if len(results) == len(TABLES):
            print(f"{archive.stem} already processed")
            return

        # Stage only changed tables on the same volume. A late conversion
        # failure must leave the entire previously published quarter intact.
        staging = folder / f".build-{uuid4().hex}"
        staging.mkdir()
        try:
            source = staging / "input.tsv"
            changed = [table for table in TABLES if table not in results]
            for table in changed:
                print(f"{archive.stem} {table}", flush=True)
                pending = staging / f"{table}.parquet"
                with z.open(members[table]) as stream, source.open("wb") as output:
                    shutil.copyfileobj(stream, output, length=1024 * 1024)
                rows = convert_table(db, table, source, pending)
                source.unlink()
                verify_table(db, pending, rows)
                results[table] = {"rows": rows, "bytes": pending.stat().st_size}
            summary = {"archive": archive.name, "source_crc": checksums, "tables": results}
            (staging / marker.name).write_text(json.dumps(summary, indent=2), encoding="utf-8")
            publish_quarter(folder, staging, changed)
        finally:
            # Preserve backups for manual recovery if rollback itself failed.
            if not any(staging.glob("*.old")):
                shutil.rmtree(staging)


def publish_quarter(folder: Path, staging: Path, changed: list[str]) -> None:
    # Move the marker out first and restore it last, including on rollback.
    # Backups use renames, so they don't need a second copy of the old data.
    names = ["summary.json", *(f"{table}.parquet" for table in changed)]
    moved, installed = [], []
    try:
        for name in names:
            target = folder / name
            if target.exists():
                target.replace(staging / f"{name}.old")
                moved.append(name)
        for name in reversed(names):
            (staging / name).replace(folder / name)
            installed.append(name)
    except (OSError, KeyboardInterrupt):
        for name in installed:
            (folder / name).unlink(missing_ok=True)
        for name in reversed(moved):
            (staging / f"{name}.old").replace(folder / name)
        raise
    for name in moved:
        (staging / f"{name}.old").unlink()


def process(data_dir: Path, period: str | None = None, force: bool = False, repair: bool = False) -> int:
    raw = data_dir / "sec"
    manifest = raw / "manifest.csv"
    if not manifest.is_file():
        raise ValueError(f"Missing {manifest}. Collect the SEC sources before converting archives.")
    with manifest.open(encoding="utf-8-sig", newline="") as source:
        releases = [
            row for row in csv.DictReader(source)
            if row["dataset"] == "nport" and (period is None or row["period"] == period)
        ]
    if not releases:
        raise ValueError(f"No matching N-PORT release in {raw / 'manifest.csv'}")

    failures = 0
    for row in releases:
        quarter = row["period"]
        try:
            if row["status"] != "downloaded":
                raise ValueError(row["gap_reason"] or "Archive not downloaded")
            if not PERIOD.fullmatch(quarter):
                raise ValueError("Invalid manifest quarter")
            archive = raw / row["local_filename"]
            if archive.stat().st_size != int(row["size_bytes"]):
                raise ValueError("Archive size differs from manifest. Rerun the collector.")
            process_archive(archive, data_dir / "processed" / "nport" / quarter, force, repair)
        except (BadZipFile, OSError, ValueError, duckdb.Error) as exc:
            failures += 1
            print(f"{quarter or 'N-PORT index'} failed - {exc}", flush=True)
    print(f"{len(releases) - failures} releases ready, {failures} gaps or errors")
    return int(bool(failures))
