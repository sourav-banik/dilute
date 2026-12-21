"""Discover SEC releases from the published links, including older filenames."""

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlsplit

BASE = "https://www.sec.gov/data-research/sec-markets-data/"
INDEXES = {
    "nport": BASE + "form-n-port-data-sets",
    "series_class": BASE + "investment-company-series-class-information",
}


@dataclass
class Record:
    dataset: str
    period: str
    source_url: str
    local_filename: str
    status: str = "gap"
    gap_reason: str = "Download not attempted yet"
    size_bytes: int = 0
    etag: str = ""
    last_modified: str = ""


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = {}
        self.href = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = []

    def handle_data(self, data):
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links[self.href] = "".join(self.label)
            self.href = None


def release_period(dataset: str, text: str) -> str:
    if dataset == "nport":
        match = re.search(r"(20\d{2})[\s_-]*Q([1-4])", text, re.I)
        return f"{match[1]}Q{match[2]}" if match else ""
    match = re.search(r"20\d{2}", text)
    return match[0] if match else ""


def discover(dataset: str, html: str) -> list[Record]:
    page = INDEXES[dataset]
    links = Links()
    links.feed(html)
    links.close()
    extensions = ("zip",) if dataset == "nport" else ("csv", "xml")
    records = []
    seen = set()
    available = set()
    for href, label in links.links.items():
        url = urldefrag(urljoin(page, href.strip())).url
        parts = urlsplit(url)
        name = parts.path.rsplit("/", 1)[-1]
        ext = name.rsplit(".", 1)[-1].lower()
        if ext not in extensions or url in seen:
            continue
        seen.add(url)
        period = release_period(dataset, label) or release_period(dataset, name)
        if parts.scheme != "https" or parts.hostname not in {"www.sec.gov", "sec.gov"}:
            records.append(Record(dataset, period, url, "", gap_reason="Unexpected SEC link host or scheme"))
        elif not period:
            records.append(Record(dataset, "", url, "", gap_reason="Unrecognized period"))
        elif (period, ext) in available:
            records.append(Record(dataset, period, url, "", gap_reason=f"Duplicate {ext} for period"))
        else:
            available.add((period, ext))
            records.append(Record(dataset, period, url, f"{dataset}/{period}.{ext}"))

    if not available:
        raise ValueError(f"No dated {'/'.join(extensions)} links found on SEC page")

    # Audit holes only up to the latest published release, never a future quarter.
    latest = max(period for period, ext in available)
    first = 2019 if dataset == "nport" else 2010
    for year in range(first, int(latest[:4]) + 1):
        suffixes = ("Q1", "Q2", "Q3", "Q4") if dataset == "nport" else ("",)
        for suffix in suffixes:
            period = f"{year}{suffix}"
            if period > latest or (dataset == "nport" and period < "2019Q4"):
                continue
            for ext in extensions:
                if (period, ext) not in available:
                    reason = f"No {ext.upper()} link on SEC page"
                    records.append(Record(dataset, period, page, "", gap_reason=reason))
    return sorted(records, key=lambda row: (row.period, row.local_filename))
