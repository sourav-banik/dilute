import csv
import unittest
from contextlib import redirect_stdout
from datetime import date
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import duckdb

from src.cli import main
from src.data import history, returns
from src.data.common import write_csv
from src.data.nport import TABLES
from src.data.universe import DETAIL
from tests.data.archive_fixture import write_quarter


class CompoundingTests(unittest.TestCase):
    def calculate(self, values):
        months = [(returns.month_end(date(2020, 1, 1), i), v) for i, v in enumerate(values)]
        return returns.quarter(months, True)

    def test_compound_in_percentage_points(self):
        result = self.calculate([10, -10, 0])
        self.assertEqual(result["quarter_return_pct"], Decimal("-1"))
        self.assertTrue(result["usable"])
        self.assertEqual(self.calculate([0, 0, 0])["quarter_return_pct"], 0)
        self.assertEqual(self.calculate([-100, 50, 1])["quarter_return_pct"], -100)
        self.assertEqual(self.calculate([-101, 0, 0])["return_status"], "invalid_return")

    def test_missing_month_is_not_zero(self):
        result = self.calculate([10, None, 0])
        self.assertEqual(result["missing_months"], "2020-02")
        self.assertIsNone(result["quarter_return_pct"])
        self.assertFalse(result["usable"])


class ReturnCoverageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.log = self.enterContext(redirect_stdout(StringIO()))
        self.folder = self.root / "processed"
        self.archive("2019Q4", [
            ("A", "S1", "2019-09-30", "2019-11-27", [
                ("MUTUAL", 80, 90, 70), ("C1", 10, -10, 0), ("C2", 1, "", 3),
                ("C4", 2, 3, 4), ("C4", 5, 6, 7),
            ]),
            ("B", "S2", "2019-10-31", "2019-12-20", [("C5", 1, 2, 3)]),
        ])
        self.archive("2020Q2", [
            ("C", "S1", "2020-02-28", "2020-04-15", [("C1", 99, 10, -10), ("C2", 0, 1, "")]),
        ])
        self.archive("2020Q3", [
            ("D", "S1", "2020-05-29", "2020-07-10", [("C1", 2, 30, 40), ("C2", 0, 2, 3)]),
            ("E", "S1", "2020-05-29", "2020-08-15", [("C1", 0, 30, 40), ("C2", 0, 2, 3)]),
        ])
        directory = self.folder / "universe"
        directory.mkdir()
        write_csv(directory / "2019Q4.csv", DETAIL, [
            dict(period="2019Q4", as_of="2019-12-31", snapshot_date="2019-07-09",
                 ticker=f"T{i}", series_id="S2" if i == 5 else "S1", class_id=f"C{i}",
                 accession="B" if i == 5 else "A", status="eligible", futures_pct=0) for i in range(1, 6)
        ])
        history.build(self.root)

    def archive(self, period, filings):
        tables = {table: [] for table in TABLES}
        for acc, sid, end, published, classes in filings:
            key = {"ACCESSION_NUMBER": acc}
            tables["SUBMISSION"].append(dict(**key, REPORT_DATE=end, FILING_DATE=published,
                                              SUB_TYPE="NPORT-P/A" if acc == "E" else "NPORT-P"))
            tables["FUND_REPORTED_INFO"].append(dict(**key, SERIES_ID=sid, NET_ASSETS=1000))
            if acc != "B":
                tables["FUND_REPORTED_HOLDING"].append(dict(
                    **key, HOLDING_ID=acc, ASSET_CAT="EC", ISSUER_TYPE="CORP", PAYOFF_PROFILE="Long",
                    CURRENCY_CODE="USD", CURRENCY_VALUE=1000, PERCENTAGE=100, ISSUER_CUSIP="02079K305",
                    INVESTMENT_COUNTRY="US",
                ))
            for n, (cid, first, second, third) in enumerate(classes):
                tables["MONTHLY_TOTAL_RETURN"].append(dict(
                    **key, CLASS_ID=cid, MONTHLY_TOTAL_RETURN_ID=n,
                    MONTHLY_TOTAL_RETURN1=first, MONTHLY_TOTAL_RETURN2=second, MONTHLY_TOTAL_RETURN3=third,
                ))
        write_quarter(self.root, period, tables)

    def read(self, name):
        with (self.folder / "returns" / f"{name}-2019Q4.csv").open(newline="") as f:
            return list(csv.DictReader(f))

    def test_exact_class_and_usable_dates(self):
        self.assertEqual(returns.build(self.root, "2019Q4"), 0)
        rows = {row["class_id"]: row for row in self.read("quarterly")}
        self.assertEqual(len(rows), 5)
        self.assertEqual(Decimal(rows["C1"]["quarter_return_pct"]), -1)
        self.assertEqual(rows["C1"]["positions"], "1")
        self.assertEqual(rows["C1"]["month1_end"], "2019-07-31")
        self.assertEqual(rows["C2"]["quarter_return_pct"], "")
        self.assertEqual(rows["C2"]["missing_months"], "2019-08")
        self.assertEqual(rows["C3"]["return_status"], "missing_class")
        self.assertEqual(rows["C4"]["return_status"], "ambiguous_class")
        self.assertEqual(rows["C5"]["return_status"], "complete")
        self.assertEqual(rows["C5"]["usable"], "False")
        coverage, = self.read("coverage")
        self.assertEqual(coverage["usable_pairs"], "1")
        self.assertEqual(coverage["classes_missing_months"], "1")
        self.assertEqual(coverage["missing_class"], "1")
        self.assertEqual(coverage["ambiguous_class"], "1")

    def test_validation_does_not_require_a_complete_return(self):
        self.assertEqual(main(["data", "validate", "--period", "2019Q4", "--data-dir", str(self.root)]), 0)
        folder = self.folder / "validation"
        with (folder / "summary-2019Q4.csv").open(newline="") as stream:
            row, = csv.DictReader(stream)
        self.assertEqual(row["optimization_eligible"], "4")
        self.assertEqual(row["excluded"], "1")
        original = (folder / "classes-2019Q4.csv").read_bytes()
        self.assertEqual(returns.build(self.root, "2019Q4"), 0)
        self.assertEqual(original, (folder / "classes-2019Q4.csv").read_bytes())

    def test_missing_screen_and_unobserved_outcome(self):
        self.assertEqual(returns.build(self.root), 1)
        with (self.folder / "returns/coverage.csv").open(newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["status"] for r in rows], ["complete", "gap", "gap"])
        self.assertEqual(rows[1]["usable_pairs"], "")
        returns.build(self.root, "2019Q4", date(2019, 12, 31))
        self.assertEqual(self.read("forward")[0]["return_status"], "not_yet_observable")

    def test_transient_decompression_failure_retries_once(self):
        attempts = []
        read = returns.reported_returns

        def fail_once(db, key, cutoff):
            attempts.append(db.execute("SELECT current_setting('threads')").fetchone()[0])
            if len(attempts) == 1:
                raise duckdb.InvalidInputException("ZSTD Decompression failure")
            return read(db, key, cutoff)

        with patch.object(returns, "reported_returns", side_effect=fail_once):
            self.assertEqual(returns.build(self.root, "2019Q4"), 0)
        self.assertEqual(attempts, [2, 1])
        self.assertEqual(len(self.read("quarterly")), 5)

    def test_repeated_failure_records_source_and_keeps_other_quarters(self):
        with duckdb.connect(str(self.folder / history.DATABASE)) as db:
            db.execute("UPDATE periods SET has_screen = true")
        read = returns.reported_returns
        attempted = []

        def fail_middle(db, key, cutoff):
            attempted.append(key)
            if key == "2020Q2":
                raise duckdb.InvalidInputException(
                    f'Failed to read file "{self.folder.as_posix()}/nport/2020Q2/FUND_REPORTED_HOLDING.parquet": '
                    'ZSTD Decompression failure'
                )
            return read(db, key, cutoff)

        with patch.object(returns, "reported_returns", side_effect=fail_middle):
            self.assertEqual(returns.build(self.root), 1)
        self.assertEqual(attempted, ["2019Q4", "2020Q2", "2020Q2", "2020Q3"])
        with (self.folder / "returns/coverage.csv").open(newline="") as source:
            reports = list(csv.DictReader(source))
        self.assertEqual([r["status"] for r in reports], ["complete", "gap", "complete"])
        self.assertIn("--repair --period 2020Q2", reports[1]["gap_reason"])
        with (self.folder / "returns/quarterly.csv").open(newline="") as source:
            self.assertEqual(len(list(csv.DictReader(source))), 5)

    def test_outcomes_respect_publication_dates_and_calendar_months(self):
        for through, expected, source in [
            ("2020-06-30", None, ""), ("2020-07-31", "0.98", "D"), ("2020-09-30", "-1", "E"),
        ]:
            returns.build(self.root, "2019Q4", date.fromisoformat(through))
            row = self.read("forward")[0]
            self.assertEqual(row["month2_end"], "2020-02-29")
            self.assertEqual(row["month1_accession"], "C")
            self.assertEqual(row["month3_accession"], source)
            if expected is None:
                self.assertEqual(row["return_status"], "no_public_report")
                self.assertEqual(row["unpublished_months"], "2020-03")
                self.assertEqual(row["missing_months"], "2020-03")
                self.assertEqual(row["quarter_return_pct"], "")
            else:
                self.assertEqual(self.read("forward")[1]["return_status"], "missing_month")
                self.assertEqual(Decimal(row["quarter_return_pct"]), Decimal(expected))
            self.assertEqual(Decimal(self.read("quarterly")[0]["quarter_return_pct"]), -1)
            missing = "2020-02,2020-03" if expected is None else "2020-02"
            self.assertEqual(self.read("forward")[1]["missing_months"], missing)
