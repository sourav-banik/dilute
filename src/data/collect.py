"""Collect SEC N-PORT and investment company series and class releases."""

import csv
import shutil
import time
from dataclasses import asdict, fields
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

from .catalog import INDEXES, Record, discover
from .common import write_csv

FETCH_ERRORS = (OSError, HTTPException, ValueError, BadZipFile)


class SecClient:
    def __init__(self, user_agent: str):
        self.user_agent = user_agent
        self.next_request = 0.0

    def open(self, url: str, headers: dict | None = None):
        time.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 0.5
        request = Request(url, headers={"User-Agent": self.user_agent, **(headers or {})})
        return urlopen(request, timeout=120)


def check_file(path: Path, extension: str) -> None:
    """Check the container without unpacking the quarterly archives."""
    if extension == ".zip":
        with ZipFile(path) as archive:
            if not any(item.file_size for item in archive.infolist()):
                raise ValueError("Empty ZIP archive")
        return

    with path.open("rb") as source:
        prefix = source.read(4096)
    if prefix.startswith((b"\xff\xfe", b"\xfe\xff")):
        prefix = prefix.decode("utf-16", errors="replace").encode()
    prefix = prefix.removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    if not prefix or b"<html" in prefix or b"<!doctype html" in prefix:
        raise ValueError("Empty file or HTML returned instead of data")
    if extension == ".csv" and b"," not in prefix:
        raise ValueError("Expected comma-separated data")
    if extension == ".xml" and not prefix.startswith(b"<"):
        raise ValueError("Expected XML data")


def download(client: SecClient, row: Record, target: Path, cached: Record | None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    headers = {}
    if cached and cached.etag:
        headers["If-None-Match"] = cached.etag
    if cached and cached.last_modified:
        headers["If-Modified-Since"] = cached.last_modified
    try:
        try:
            stream = client.open(row.source_url, headers) if headers else client.open(row.source_url)
        except HTTPError as exc:
            if exc.code != 304 or cached is None or not headers:
                raise
            exc.close()
            row.size_bytes = target.stat().st_size
            row.etag, row.last_modified = cached.etag, cached.last_modified
            return
        with stream as response, partial.open("wb") as output:
            expected = response.headers.get("Content-Length")
            row.etag = response.headers.get("ETag", "")
            row.last_modified = response.headers.get("Last-Modified", "")
            shutil.copyfileobj(response, output, length=1024 * 1024)
            size = output.tell()
        if expected is not None and size != int(expected):
            raise ValueError(f"Incomplete download ({size} of {expected} bytes)")
        check_file(partial, target.suffix)
        partial.replace(target)
        row.size_bytes = size
    finally:
        partial.unlink(missing_ok=True)


def save_manifest(path: Path, records: list[Record]) -> None:
    write_csv(path, [field.name for field in fields(Record)], map(asdict, records))


def collect(data_dir: Path, client: SecClient, *, refresh: bool = False) -> int:
    root = data_dir / "sec"
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / "manifest.csv"
    previous = []
    if manifest.exists():
        with manifest.open(encoding="utf-8", newline="") as source:
            for row in csv.DictReader(source):
                previous.append(Record(size_bytes=int(row.pop("size_bytes") or 0), **row))
    cache = {
        (row.source_url, row.local_filename): row
        for row in previous if row.status == "downloaded"
    }

    records = []
    failed_indexes = set()
    for dataset, page in INDEXES.items():
        print(f"Discovering {dataset} releases...", flush=True)
        try:
            with client.open(page) as response:
                html = response.read().decode("utf-8")
            records.extend(discover(dataset, html))
        except FETCH_ERRORS as exc:
            # Keep known releases visible even if an index is temporarily unavailable.
            failed_indexes.add(dataset)
            records.extend(row for row in previous if row.dataset == dataset and row.period)
            records.append(Record(dataset, "", page, "", gap_reason=f"Discovery failed: {exc}"))

    pending = []
    for row in records:
        if not row.local_filename:
            continue
        target = root / row.local_filename
        cached = cache.get((row.source_url, row.local_filename))
        if cached and (not target.is_file() or target.stat().st_size != cached.size_bytes):
            cached = None
        if cached and (row.dataset in failed_indexes or
                       (not refresh and not cached.etag and not cached.last_modified)):
            row.status, row.gap_reason, row.size_bytes = "downloaded", "", cached.size_bytes
        elif row.dataset in failed_indexes:
            row.status, row.gap_reason, row.size_bytes = "gap", "Cannot verify release without index", 0
        else:
            row.status, row.gap_reason, row.size_bytes = "gap", "Download not attempted yet", 0
            pending.append((row, None if refresh else cached))

    # Checkpoint the entire inventory so even an interrupted run is auditable.
    save_manifest(manifest, records)
    for index, (row, cached) in enumerate(pending, 1):
        print(f"[{index}/{len(pending)}] {row.local_filename}", flush=True)
        try:
            download(client, row, root / row.local_filename, cached)
            row.status, row.gap_reason = "downloaded", ""
        except FETCH_ERRORS as exc:
            row.gap_reason = f"{type(exc).__name__}: {exc}"
            print(f"  {row.gap_reason}", flush=True)
        save_manifest(manifest, records)

    gaps = [row for row in records if row.status == "gap"]
    for row in gaps:
        print(f"Gap - {row.dataset} {row.period} {row.source_url} - {row.gap_reason}")
    print(f"{len(records) - len(gaps)} files available, {len(gaps)} gaps. Manifest: {manifest}")
    return int(bool(gaps))
