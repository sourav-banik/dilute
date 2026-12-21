from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from unittest.mock import patch

from src.cli import main
from src.exposure import exposure_report, load_weight_matrix
from tests.data.company_fixture import LEI, OTHER, CompanyFixture


class FilingTests(CompanyFixture):
    def test_portfolio_exposure_from_dated_filings(self):
        self.position("1", 10, LEI)
        self.position("2", 90, OTHER)
        self.db.execute("""
            INSERT INTO filing_history
            SELECT * REPLACE ('C' AS accession_number, 'S2' AS series_id)
            FROM filing_history WHERE accession_number = 'A';
            INSERT INTO universe_history
            SELECT * REPLACE ('C' AS accession_number, 'S2' AS series_id, 'C2' AS class_id, 'BBB' AS ticker)
            FROM universe_history;
            INSERT INTO fund_reported_holding
            SELECT * REPLACE ('C' AS accession_number, 'B' || holding_id AS holding_id,
                              CASE WHEN holding_id='1' THEN 50 ELSE 950 END AS currency_value,
                              CASE WHEN holding_id='1' THEN 5 ELSE 95 END AS percentage)
            FROM fund_reported_holding;
        """)
        with self.assertRaisesRegex(ValueError, "No eligible ETF screen"):
            load_weight_matrix(self.db, date(2019, 11, 30), ["AAA"])
        with self.assertRaisesRegex(ValueError, "ZZZ"):
            load_weight_matrix(self.db, date(2019, 12, 31), ["AAA", "ZZZ"])

        portfolio = StringIO("ticker,value_usd\nBBB,4000\nAAA,6000\n")
        with patch("src.data.nport.open_history", return_value=self.db.cursor()), \
                patch("pathlib.Path.open", return_value=portfolio), redirect_stdout(StringIO()) as output:
            main(["exposure", "--portfolio", "portfolio.csv", "--analysis-date", "2019-12-31",
                  "--cash-budget", "2000"])
        self.assertIn(f"LEI:{LEI} | Same name | $800.00 | 8.0000%", output.getvalue())
        self.db.execute("UPDATE fund_reported_holding SET percentage=1 WHERE holding_id='1'")
        with self.assertRaisesRegex(ValueError, "AAA.*weight_mismatch"):
            load_weight_matrix(self.db, date(2019, 12, 31), ["AAA", "BBB"])

    def test_duplicate_registration_with_one_confirmed_class_is_display_only(self):
        self.position("1", 98, LEI)
        self.position("2", 2, derivative="SWP")
        self.db.execute("""
            UPDATE universe_history SET status='excluded', reason='ambiguous_ticker_mapping',
                unsupported_derivatives=1;
            INSERT INTO universe_history SELECT * REPLACE ('S2' AS series_id,
                'C2' AS class_id, NULL AS accession_number) FROM universe_history;
            INSERT INTO monthly_total_return VALUES ('2019Q4','A','C1');
        """)
        day = date(2019, 12, 31)
        report_rows, notes = exposure_report(self.db, day, {"AAA": 1000})
        self.assertEqual(report_rows.loc[f"LEI:{LEI}", "exposure_usd"], 980)
        self.assertIn("excluded from optimization", notes[0])
        self.assertIn("C1", notes[0])
        self.assertFalse(self.db.execute("FROM validated_as_of(?)", [day]).fetchall())
        with self.assertRaisesRegex(ValueError, "ambiguous_ticker_mapping"):
            load_weight_matrix(self.db, day, ["AAA"])
        with self.assertRaisesRegex(ValueError, "No eligible ETF screen"):
            exposure_report(self.db, date(2020, 2, 12), {"AAA": 1000})
        self.db.execute("UPDATE fund_reported_holding SET percentage=2 WHERE holding_id='1'")
        with self.assertRaisesRegex(ValueError, "weight_mismatch"):
            exposure_report(self.db, day, {"AAA": 1000})

    def test_inspection_requires_exactly_one_confirmed_class(self):
        self.position("1", 100, LEI)
        self.db.execute("""
            UPDATE universe_history SET status='excluded', reason='ambiguous_ticker_mapping';
            INSERT INTO universe_history SELECT * REPLACE ('C2' AS class_id) FROM universe_history;
        """)
        day = date(2019, 12, 31)
        with self.assertRaisesRegex(ValueError, "No eligible filing"):
            exposure_report(self.db, day, {"AAA": 1000})
        self.db.execute("INSERT INTO monthly_total_return VALUES ('2019Q4','A','C1')")
        _, notes = exposure_report(self.db, day, {"AAA": 1000})
        self.assertIn("C1", notes[0])
        self.db.execute("INSERT INTO monthly_total_return VALUES ('2019Q4','A','C2')")
        with self.assertRaisesRegex(ValueError, "Ambiguous ETF ticker"):
            exposure_report(self.db, day, {"AAA": 1000})

    def test_partial_company_rows_fail_for_a_selected_fund(self):
        self.add_purchase_fund()
        self.omit_one_company()
        with self.assertRaisesRegex(ValueError, "Incomplete company positions for: BBB"):
            load_weight_matrix(self.db, date(2019, 12, 31), ["AAA", "BBB"])
