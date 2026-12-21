import json
import unittest
from contextlib import redirect_stdout
from datetime import date
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from src.data.catalog import Record
from src.data.collect import save_manifest
from src.data.nport import TABLES, connect, convert_table
from src.data.process import process
from src.data.trace import trace

FIRST = "0000000001-19-000001"
SECOND = "0000000002-19-000002"


def make_archive(path, missing_field=None):
    data = {
        "SUBMISSION": [
            dict(ACCESSION_NUMBER=FIRST, FILING_DATE="30-OCT-2019", REPORT_DATE="30-SEP-2019"),
            dict(ACCESSION_NUMBER=SECOND, FILING_DATE="2019-11-01"),
        ],
        "FUND_REPORTED_INFO": [
            dict(ACCESSION_NUMBER=FIRST, SERIES_NAME="One", SERIES_ID="S000000001", NET_ASSETS="10000.25"),
            dict(ACCESSION_NUMBER=SECOND, SERIES_NAME="Two", NET_ASSETS="999.99"),
        ],
        "FUND_REPORTED_HOLDING": [
            dict(ACCESSION_NUMBER=FIRST, HOLDING_ID="01", ISSUER_NAME='ACME "A"',
                 ISSUER_CUSIP="000123456", CURRENCY_VALUE="3000.25", PERCENTAGE=".000042133658"),
            dict(ACCESSION_NUMBER=FIRST, HOLDING_ID="02", ISSUER_NAME="Company B", CURRENCY_VALUE="7000"),
            dict(ACCESSION_NUMBER=SECOND, HOLDING_ID="03", ISSUER_NAME="Other fund holding"),
        ],
        "IDENTIFIERS": [
            dict(HOLDING_ID="01", IDENTIFIERS_ID="11", IDENTIFIER_TICKER="NA"),
            dict(HOLDING_ID="01", IDENTIFIERS_ID="12", IDENTIFIER_ISIN="US0001234567"),
        ],
        "MONTHLY_TOTAL_RETURN": [
            dict(ACCESSION_NUMBER=FIRST, MONTHLY_TOTAL_RETURN_ID="1", CLASS_ID="C000000123",
                 MONTHLY_TOTAL_RETURN1="-6.1", MONTHLY_TOTAL_RETURN3="0"),
        ],
    }
    with ZipFile(path, "w") as archive:
        for table, rows in data.items():
            columns = ["EXTRA"] + [c for c in reversed(TABLES[table]) if c != missing_field]
            lines = ["\t".join(columns)]
            lines.extend("\t".join(row.get(c, "") for c in columns) for row in rows)
            archive.writestr(f"release/{table}.tsv", "\n".join(lines) + "\n")


class ProcessingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.root / "processed/nport/2019Q4"
        self.archive = self.root / "sec/nport/2019Q4.zip"
        self.archive.parent.mkdir(parents=True)
        self.log = StringIO()
        self.enterContext(redirect_stdout(self.log))
        self.create_inputs()

    def create_inputs(self, missing_field=None):
        make_archive(self.archive, missing_field)
        save_manifest(self.root / "sec/manifest.csv", [
            Record("nport", "2019Q4", "test", "nport/2019Q4.zip",
                   "downloaded", "", self.archive.stat().st_size),
            Record("nport", "2020Q1", "test", "", gap_reason="Missing archive"),
            Record("series_class", "2019", "test", "", gap_reason="Unrelated gap"),
        ])

    def test_parquet_types_and_trace(self):
        self.assertEqual(process(self.root, "2019Q4"), 0, self.log.getvalue())
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertEqual(set(summary["tables"]), set(TABLES))
        self.assertEqual(summary["tables"]["FUND_REPORTED_HOLDING"]["rows"], 3)
        with connect(self.output) as db:
            submissions = db.read_parquet(str(self.output / "SUBMISSION.parquet"))
            self.assertNotIn("EXTRA", submissions.columns)
            self.assertEqual(submissions.order("ACCESSION_NUMBER").limit(1).fetchall()[0][:2],
                             (FIRST, date(2019, 10, 30)))
            returns = db.read_parquet(str(self.output / "MONTHLY_TOTAL_RETURN.parquet"))
            self.assertEqual(returns.fetchall(), [(FIRST, "1", "C000000123", Decimal("-6.1"), None, 0)])
        trace(self.output, FIRST)
        text = self.log.getvalue()
        for value in (FIRST, "10,000.25", "2 shown of 2", "000123456", "0.000042133658", "Company B", "NA"):
            self.assertIn(value, text)
        self.assertEqual(text.count('ACME "A"'), 1)
        self.assertNotIn("Other fund holding", text)
        self.log.seek(0)
        self.log.truncate()
        trace(self.output, FIRST, holding_id="02")
        self.assertIn("Company B", self.log.getvalue())
        self.assertIn("1 shown of 2", self.log.getvalue())
        self.assertNotIn("ACME", self.log.getvalue())
        with self.assertRaisesRegex(ValueError, "No holding"):
            trace(self.output, FIRST, holding_id="03")
        with self.assertRaisesRegex(ValueError, "No filing"):
            trace(self.output, "missing")

    def test_resume_and_report_other_quarter_gap(self):
        self.assertEqual(process(self.root, "2019Q4"), 0, self.log.getvalue())
        self.assertEqual(process(self.root), 1)
        self.assertIn("already processed", self.log.getvalue())
        self.assertIn("Missing archive", self.log.getvalue())
        self.assertNotIn("Unrelated gap", self.log.getvalue())
        trace(self.output, limit=1)
        self.assertIn("1 shown of 2", self.log.getvalue())

    def test_repair_detects_same_size_corruption_and_reuses_other_tables(self):
        self.assertEqual(process(self.root, "2019Q4"), 0)
        holdings = self.output / "FUND_REPORTED_HOLDING.parquet"
        intact = self.output / "SUBMISSION.parquet"
        modified = intact.stat().st_mtime_ns
        with holdings.open("r+b") as stream:
            stream.seek(4)
            stream.write(b"\x00" * 60)
        self.assertEqual(process(self.root, "2019Q4", repair=True), 0, self.log.getvalue())
        self.assertIn("rebuilding FUND_REPORTED_HOLDING", self.log.getvalue())
        self.assertEqual(intact.stat().st_mtime_ns, modified)
        trace(self.output, FIRST)
        self.assertIn("2 shown of 2", self.log.getvalue())

    def test_multiple_row_groups_preserve_every_identifier(self):
        source = self.root / "identifiers.tsv"
        target = self.root / "identifiers.parquet"
        with source.open("w", encoding="utf-8", newline="") as stream:
            stream.write("\t".join(TABLES["IDENTIFIERS"]) + "\n")
            for i in range(70000):
                stream.write(f"{i}\t{i}\t\tNA\t\t\n")
        with connect(self.root) as db:
            self.assertEqual(convert_table(db, "IDENTIFIERS", source, target), 70000)
            counts = db.execute("""
                SELECT count(DISTINCT HOLDING_ID), count(IDENTIFIER_TICKER)
                FROM read_parquet(?)
            """, [str(target)]).fetchone()
            self.assertEqual(counts, (70000, 70000))
            groups = db.execute("""
                SELECT count(DISTINCT row_group_id) FROM parquet_metadata(?)
            """, [str(target)]).fetchall()[0][0]
            self.assertGreater(groups, 1)

    def test_failed_last_table_preserves_previous_quarter(self):
        self.assertEqual(process(self.root, "2019Q4"), 0)
        before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.output.iterdir() if p.is_file()}
        self.create_inputs(missing_field="CLASS_ID")
        self.assertEqual(process(self.root, "2019Q4", force=True), 1)
        after = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.output.iterdir() if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse(list(self.output.glob(".build-*")))

    def test_mid_publish_failure_restores_previous_generation(self):
        self.assertEqual(process(self.root, "2019Q4"), 0)
        before = {p.name: p.read_bytes() for p in self.output.iterdir() if p.is_file()}
        original = Path.replace

        def interrupt(source, target):
            if source.parent.name.startswith(".build-") and source.name == "IDENTIFIERS.parquet":
                raise OSError("interrupted publication")
            return original(source, target)

        with patch.object(Path, "replace", interrupt):
            self.assertEqual(process(self.root, "2019Q4", force=True), 1)
        self.assertIn("interrupted publication", self.log.getvalue())
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.output.iterdir() if p.is_file()})

    def test_incomplete_quarter_is_not_published(self):
        self.create_inputs(missing_field="NET_ASSETS")
        self.assertEqual(process(self.root), 1)
        self.assertIn("missing columns: NET_ASSETS", self.log.getvalue())
        self.assertFalse((self.output / "summary.json").exists())
        self.assertFalse(list(self.output.glob("*.part")))
        with self.assertRaisesRegex(ValueError, "No completed quarter"):
            trace(self.output)
