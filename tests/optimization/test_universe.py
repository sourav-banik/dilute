import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import duckdb
import pandas as pd

from src.cli import main
from src.exposure import load_company_positions
from src.optimization import audit_purchases, run_universe
from tests import present
from tests.data.company_fixture import LEI, CompanyFixture

DAY = date(2019, 12, 31)


class UniverseScaleTests(unittest.TestCase):
    def test_sparse_synthetic_universe(self):
        # Generate 100 company positions per ETF, with a single 12% starting position.
        db = duckdb.connect()
        self.addCleanup(db.close)
        db.execute("""
            CREATE TABLE etfs AS
            SELECT 'ETF'||i ticker, 's'||i series_id, 'c'||i class_id, 'acc'||i accession_number,
                   '2019Q4' archive_period, DATE '2019-09-30' holdings_date,
                   DATE '2019-11-27' public_release_date, 100 positions, 100.0 stock_weight_pct,
                   true optimization_eligible, NULL::VARCHAR optimization_exclusion
            FROM range(500) AS funds(i);
            CREATE MACRO eligible_as_of(d) AS TABLE FROM etfs;
            CREATE MACRO validated_as_of(d,p) AS TABLE FROM etfs;
            CREATE MACRO company_exposures_as_of(d,x,p,a) AS TABLE
            SELECT 'acc'||i accession_number, 'issuer'||((i*10+j)%5000) company_id,
                   company_id company_name, false is_uncertain, 1 position_count,
                   CASE WHEN i=0 AND j=0 THEN 12 WHEN i=0 THEN 88/99 ELSE 1 END weight_pct
            FROM range(500) AS funds(i), range(100) AS stocks(j);
        """)
        with patch("src.optimization.universe.open_history", return_value=db.cursor()):
            run = run_universe(Path("."), DAY, {"ETF0": 10000}, 0.10, 2000)
        self.assertEqual(run.summary["status"], "feasible", run.summary)
        self.assertEqual(run.summary["fund_count"], 500)
        self.assertEqual(run.summary["checked_companies"], 5000)
        self.assertAlmostEqual(run.summary["density"], 0.02)
        self.assertAlmostEqual(run.summary["required_cash_usd"], 2000)
        self.assertTrue(present(run.companies)["within_cap"].all())


class UniverseTests(CompanyFixture):
    def setUp(self):
        super().setUp()
        self.add_purchase_fund()

    def calculate(self, cap=0.10, budget=2000, ticker="AAA", day=DAY):
        with patch("src.optimization.universe.open_history", return_value=self.db.cursor()):
            return run_universe(Path("."), day, {ticker: 10000}, cap, budget)

    def test_full_universe_uses_validated_filings_without_requiring_returns(self):
        # A third screened ETF has an invalid weight. It must stay excluded.
        self.db.execute("""
            INSERT INTO filing_history
            SELECT * REPLACE ('D' AS accession_number, 'S3' AS series_id)
            FROM filing_history WHERE accession_number = 'A';
            INSERT INTO universe_history
            SELECT * REPLACE ('D' AS accession_number, 'S3' AS series_id, 'C3' AS class_id, 'CCC' AS ticker)
            FROM universe_history WHERE accession_number = 'A';
            INSERT INTO fund_reported_holding
            SELECT * REPLACE ('D' AS accession_number, 'D1' AS holding_id, 1 AS percentage)
            FROM fund_reported_holding WHERE holding_id = '1';
        """)
        run = self.calculate()
        self.assertEqual(run.summary["status"], "feasible", run.summary)
        self.assertEqual(run.summary["exclusions"], {"weight_mismatch": 1})
        self.assertEqual(run.summary["fund_count"], 2)
        self.assertEqual(run.summary["company_count"], 11)
        self.assertEqual(run.plan.purchases_usd, {"BBB": 2000})
        self.assertTrue(present(run.companies)["within_cap"].all())
        self.assertAlmostEqual(run.companies.at[f"LEI:{LEI}", "weight"], 1200 / 12000)

    def test_budget_shortfall_is_audited_and_distinct_from_impossible(self):
        short = self.calculate(budget=1500)
        self.assertEqual(short.summary["status"], "insufficient_cash")
        self.assertEqual(short.summary["shortfall_usd"], 500)
        self.assertEqual(short.summary["checked_companies"], 11)
        impossible = self.calculate(cap=0.08, budget=1000000)
        self.assertEqual(impossible.summary["status"], "impossible_limit")
        self.assertIsNone(impossible.plan.required_cash_usd)
        self.assertIsNone(impossible.companies)
        self.assertIsNone(impossible.summary["audit_seconds"])

    def test_no_cash_needed_for_compliant_portfolio(self):
        run = self.calculate(ticker="BBB", budget=0)
        self.assertEqual(run.summary["status"], "feasible")
        self.assertEqual(run.summary["required_cash_usd"], 0)
        self.assertTrue(run.summary["all_limits_hold"])
        self.assertEqual(len(run.companies), 11)

    def test_missing_held_fund_or_screen_stops_before_optimization(self):
        with patch("src.optimization.universe.optimize_purchases") as solve:
            for run in (self.calculate(ticker="MISSING"), self.calculate(day=date(2019, 11, 30))):
                self.assertEqual(run.summary["status"], "incomplete_data")
                self.assertTrue(run.summary["reason"])
                self.assertIsNone(run.plan)
            solve.assert_not_called()

    def test_partial_exposure_rows_never_silently_shrink_universe(self):
        self.omit_one_company()
        run = self.calculate()
        self.assertEqual(run.summary["status"], "incomplete_data")
        self.assertIn("BBB", run.summary["reason"])
        self.assertIsNone(run.summary["solve_seconds"])

    def test_reconciliation_detects_diverted_purchase(self):
        run = self.calculate()
        positions = load_company_positions(self.db, DAY, run.funds, ["2019Q4"])
        wrong = replace(run.plan, purchases_usd={"AAA": 2000})
        with self.assertRaisesRegex(RuntimeError, "reconciliation failed"):
            audit_purchases(positions, {"AAA": 10000}, wrong, 0.10)

    def test_cli_exports_trades_and_all_company_checks(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        csv = root / "portfolio.csv"
        csv.write_text("ticker,value_usd\nAAA,10000\n", encoding="utf-8")
        with patch("src.optimization.universe.open_history", return_value=self.db.cursor()), redirect_stdout(StringIO()) as output:
            main(["full-universe", "--analysis-date", DAY.isoformat(), "--portfolio", str(csv),
                  "--data-dir", str(root), "--company-cap", "0.10", "--cash-budget", "2000"])
        self.assertIn("Verified all 11 company limits", output.getvalue())
        folder, = (root / "results/universe").iterdir()
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        for metric in ("solve_seconds", "load_seconds", "audit_seconds", "elapsed_seconds"):
            self.assertGreaterEqual(summary[metric], 0)
        funds = pd.read_csv(folder / "funds.csv").set_index("ticker")
        self.assertEqual(funds.at["BBB", "purchase_usd"], 2000)
        self.assertEqual(funds["final_usd"].sum(), 12000)
        companies = pd.read_csv(folder / "companies.csv")
        self.assertEqual(len(companies), 11)
        self.assertTrue(companies["within_cap"].all())
        self.assertAlmostEqual(companies["weight"].max(), 0.10)
