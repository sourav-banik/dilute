import csv
import unittest
from contextlib import redirect_stdout
from email.message import Message
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.response import addinfourl
from zipfile import ZipFile

from src.data.catalog import INDEXES, discover
from src.data.collect import SecClient, collect

ZIP_URL = "https://www.sec.gov/files/2019q4_nport.zip"
CSV_URL = "https://www.sec.gov/files/investmentcompanyseriesclass2010.csv"
XML_URL = "https://www.sec.gov/files/investment_company_series_class_2010.xml"


class FixtureClient(SecClient):
    def __init__(self):
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("SUBMISSION.tsv", "ACCESSION_NUMBER\n123")
        self.pages: dict[str, bytes | BaseException] = {
            INDEXES["nport"]: b'<a href="/files/2019q4_nport.zip">2019 Q4</a>',
            INDEXES["series_class"]: (
                f'<a href="{CSV_URL}">2010</a><a href="{XML_URL}">2010</a>'
            ).encode(),
            ZIP_URL: buffer.getvalue(),
            CSV_URL: b"Series ID,Class ID\nS1,C1",
            XML_URL: b"<series/>",
        }
        self.calls = []
        self.lengths = {}
        self.etags = {}
        self.request_headers = {}

    def open(self, url, headers=None):
        self.calls.append(url)
        self.request_headers[url] = headers or {}
        if headers and url in self.etags and headers.get("If-None-Match") == self.etags[url]:
            raise HTTPError(url, 304, "Not modified", Message(), None)
        data = self.pages[url]
        if isinstance(data, BaseException):
            raise data
        metadata = Message()
        metadata["Content-Length"] = str(self.lengths.get(url, len(data)))
        if url in self.etags:
            metadata["ETag"] = self.etags[url]
        return addinfourl(BytesIO(data), metadata, url)


class CatalogTests(unittest.TestCase):
    def test_missing_quarter_and_duplicate_link(self):
        html = """
            <a href="/files/2019q4_nport.zip">2019 Q4</a>
            <a href="/files/2019q4_nport.zip#file">ZIP</a>
            <a href="/files/new.zip?download=1"><span>2020 Q2</span></a>
            <a href="/files/readme.pdf">Documentation</a>
        """
        records = discover("nport", html)
        self.assertEqual([r.period for r in records], ["2019Q4", "2020Q1", "2020Q2"])
        self.assertEqual(records[0].source_url, ZIP_URL)
        self.assertIn("No ZIP link", records[1].gap_reason)
        self.assertEqual(records[2].local_filename, "nport/2020Q2.zip")

    def test_annual_formats_are_audited_separately(self):
        html = """
            <a href="/files/investmentcompanyseriesclass2010.csv">CSV</a>
            <a href="/files/investment-company-series-class-2026-xml.xml">XML</a>
        """
        records = discover("series_class", html)
        self.assertEqual(len(records), 34)
        self.assertEqual(records[-1].local_filename, "series_class/2026.xml")
        self.assertIn("No CSV link", records[-2].gap_reason)


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.client = FixtureClient()

    def run_collection(self, expected_code):
        with redirect_stdout(StringIO()):
            self.assertEqual(collect(self.root, self.client), expected_code)
        with (self.root / "sec/manifest.csv").open(newline="") as manifest:
            return {row["source_url"]: row for row in csv.DictReader(manifest)}

    def test_download_then_reuse_and_replace_truncated_file(self):
        rows = self.run_collection(0)
        self.assertEqual(set(rows), {ZIP_URL, CSV_URL, XML_URL})
        for url, row in rows.items():
            self.assertEqual(row["status"], "downloaded")
            self.assertEqual(row["gap_reason"], "")
            path = self.root / "sec" / row["local_filename"]
            self.assertEqual(path.read_bytes(), self.client.pages[url])
        self.client.calls.clear()
        (self.root / "sec/nport/2019Q4.zip").write_bytes(b"short")
        self.run_collection(0)
        self.assertEqual(self.client.calls, [*INDEXES.values(), ZIP_URL])

    def test_failed_downloads_leave_reasons_and_no_partial_files(self):
        self.client.pages[ZIP_URL] = b"bad archive"
        self.client.pages[CSV_URL] = b"<html>Denied</html>"
        self.client.lengths[XML_URL] = 1000
        rows = self.run_collection(1)
        self.assertIn("BadZipFile", rows[ZIP_URL]["gap_reason"])
        self.assertIn("HTML", rows[CSV_URL]["gap_reason"])
        self.assertIn("Incomplete", rows[XML_URL]["gap_reason"])
        for row in rows.values():
            self.assertEqual(row["status"], "gap")
            self.assertFalse((self.root / "sec" / row["local_filename"]).exists())
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_conditional_refresh_and_forced_download(self):
        self.client.etags[CSV_URL] = "v1"
        self.run_collection(0)
        path = self.root / "sec/series_class/2010.csv"
        original = path.stat().st_mtime_ns
        self.run_collection(0)
        self.assertEqual(self.client.request_headers[CSV_URL]["If-None-Match"], "v1")
        self.assertEqual(path.stat().st_mtime_ns, original)
        self.client.pages[CSV_URL] = b"Series ID,Class ID\nS2,C2"
        self.client.etags[CSV_URL] = "v2"
        self.assertEqual(self.run_collection(0)[CSV_URL]["etag"], "v2")
        self.assertEqual(path.read_bytes(), self.client.pages[CSV_URL])
        self.client.pages[CSV_URL] = b"Series ID,Class ID\nS3,C3"
        with redirect_stdout(StringIO()):
            self.assertEqual(collect(self.root, self.client, refresh=True), 0)
        self.assertEqual(self.client.request_headers[CSV_URL], {})
        self.assertEqual(path.read_bytes(), self.client.pages[CSV_URL])

    def test_failed_listing_keeps_prior_downloads_and_reports_gap(self):
        self.run_collection(0)
        self.client.pages[INDEXES["nport"]] = TimeoutError("timed out")
        rows = self.run_collection(1)
        self.assertEqual(rows[ZIP_URL]["status"], "downloaded")
        self.assertIn("timed out", rows[INDEXES["nport"]]["gap_reason"])

    def test_interruption_leaves_complete_inventory_for_restart(self):
        self.client.pages[CSV_URL] = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.run_collection(0)
        self.client = FixtureClient()
        self.run_collection(0)
        self.assertNotIn(ZIP_URL, self.client.calls)
        self.assertIn(CSV_URL, self.client.calls)
        self.assertIn(XML_URL, self.client.calls)
