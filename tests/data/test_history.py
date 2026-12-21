import shutil
import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from src.data.common import write_csv
from src.data.history import DATABASE, build, lookup
from src.data.nport import TABLES, connect, open_history
from src.data.universe import DETAIL
from tests.data.archive_fixture import write_quarter


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.log = self.enterContext(redirect_stdout(StringIO()))
        self.folder = self.root / "processed"
        self.quarter("2019Q4", [
            ("A", "S1", "2019-09-30", "2019-10-25", "NPORT-P"),
            ("B", "S2", "2019-09-30", "2019-11-25", "NPORT-P"),
            ("C", "", "2019-09-30", "2019-11-01", "NPORT-P"),
            ("D", "S3", "2019-09-30", "2019-11-01", "NPORT-P"),
            ("E", "S4", "2019-09-30", "2019-11-02", "NT NPORT-P"),
        ])
        self.quarter("2020Q1", [
            ("F", "S1", "2019-09-30", "2020-01-10", "NPORT-P/A"),
            ("G", "S1", "2019-12-31", "2020-02-15", "NPORT-P"),
            ("H", "S1", "2019-09-30", "2020-03-01", "NPORT-P/A"),
            ("J", "S2", "2019-12-31", "2020-02-15", "NPORT-P"),
            ("I", "S2", "2019-12-31", "2020-02-15", "NPORT-P/A"),
        ])
        (self.root / "sec").mkdir()
        self.overrides = self.root / "sec/public_releases.csv"
        self.overrides.write_text("accession_number,public_release_date\nA,2019-11-27\nD,\n")
        (self.folder / "universe").mkdir()
        write_csv(self.folder / "universe/2019Q4.csv", DETAIL, [
            dict(period="2019Q4", as_of="2019-12-31", snapshot_date="2019-07-09",
                 ticker="AAA", series_id="S1", class_id="C1", accession="A", status="eligible")
        ])

    def quarter(self, period, records):
        tables = {table: [] for table in TABLES}
        for i, (accession, series, report, filed, form) in enumerate(records):
            key = dict(ACCESSION_NUMBER=accession)
            tables["SUBMISSION"].append(dict(**key, REPORT_DATE=report, FILING_DATE=filed, SUB_TYPE=form))
            tables["FUND_REPORTED_INFO"].append(dict(**key, SERIES_ID=series, NET_ASSETS="1000"))
            tables["FUND_REPORTED_HOLDING"].append(dict(**key, HOLDING_ID=str(i), ISSUER_NAME=accession))
            tables["IDENTIFIERS"].append(dict(HOLDING_ID=str(i), IDENTIFIER_TICKER=accession))
            tables["MONTHLY_TOTAL_RETURN"].append(dict(**key, CLASS_ID="C1", MONTHLY_TOTAL_RETURN1=str(i)))
        write_quarter(self.root, period, tables)

    def open_history(self):
        self.assertEqual(build(self.root), 0, self.log.getvalue())
        return connect(self.folder, database=str(self.folder / DATABASE), read_only=True)

    def test_processed_only_copy_rebinds_every_view(self):
        self.assertEqual(build(self.root), 0)
        moved = self.root / "copy"
        shutil.copytree(self.folder, moved / "processed")
        self.assertEqual(build(moved), 0)
        with connect(moved, database=str(moved / "processed" / DATABASE), read_only=True) as db:
            views = db.execute("SELECT view_name, sql FROM duckdb_views() WHERE NOT internal").fetchall()
            self.assertEqual({name for name, _ in views}, set(TABLES))
            for _, sql in views:
                self.assertIn((moved / "processed/nport").as_posix(), sql)
                self.assertNotIn((self.folder / "nport").as_posix(), sql)
            self.assertEqual(db.execute("SELECT count(*) FROM submission").fetchone(), (10,))

    def test_public_release_and_screen_dates(self):
        with self.open_history() as db:
            for table in ("reports", "filings", "holdings", "identifiers", "returns", "eligible"):
                self.assertEqual(db.execute(f"FROM {table}_as_of('2019-10-31')").fetchall(), [])
            self.assertEqual(db.execute("""
                SELECT accession_number FROM filings_as_of('2019-11-26')
            """).fetchall(), [("B",)])
            self.assertEqual(db.execute("""
                SELECT accession_number, release_basis FROM filings_as_of('2019-11-27')
                WHERE series_id='S1'
            """).fetchall(), [("A", "override")])
            self.assertFalse(db.execute("FROM eligible_as_of('2019-11-27')").fetchall())
            self.assertEqual(db.execute("SELECT ticker FROM eligible_as_of('2019-12-31')").fetchall(), [("AAA",)])
            self.assertFalse(db.execute("FROM eligible_as_of('2020-01-10')").fetchall())
            self.assertEqual(db.execute("SELECT count(*) FROM filing_history").fetchone()[0], 10)
            self.assertEqual(db.execute("SELECT count(*) FROM filing_history WHERE exclusion_reason IS NOT NULL").fetchone()[0], 3)

    def test_revision_isolation_and_latest_holdings_date(self):
        with self.open_history() as db:
            for cutoff, expected in [("2020-01-09", "A"), ("2020-01-10", "F"), ("2020-03-01", "G")]:
                for table, column in (("holdings", "issuer_name"), ("identifiers", "identifier_ticker"),
                                      ("returns", "accession_number")):
                    result = db.execute(f"SELECT {column} FROM {table}_as_of(?) WHERE series_id='S1'", [cutoff])
                    self.assertEqual(result.fetchall(), [(expected,)])
            self.assertEqual(db.execute("""
                SELECT accession_number, version_number FROM reports_as_of('2020-03-01')
                WHERE series_id='S1' ORDER BY holdings_date
            """).fetchall(), [("H", 3), ("G", 1)])
            self.assertEqual(db.execute("""
                SELECT accession_number FROM filings_as_of('2020-02-15') WHERE series_id='S2'
            """).fetchone(), ("I",))

    def test_rebuild_and_incomplete_quarter(self):
        self.assertEqual(build(self.root), 0)
        self.assertEqual(build(self.root), 0)
        (self.folder / "nport/2020Q1/summary.json").unlink()
        with self.assertRaisesRegex(ValueError, "out of date"):
            self.enterContext(open_history(self.root))
        self.assertEqual(build(self.root), 1)
        with connect(self.folder, database=str(self.folder / DATABASE), read_only=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM submission").fetchone(), (5,))
            self.assertEqual(db.execute("SELECT count(*) FROM periods WHERE gap_reason IS NOT NULL").fetchone(), (1,))
        lookup(self.root, date(2019, 10, 31), "S1")
        self.assertIn("No public filing", self.log.getvalue())
