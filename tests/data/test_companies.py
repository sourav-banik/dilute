from contextlib import redirect_stdout
from datetime import date
from decimal import Decimal
from io import StringIO

from src.data.companies import report
from tests.data.company_fixture import LEI, OTHER, CompanyFixture


class CompanyTests(CompanyFixture):
    def companies(self):
        return self.db.execute("""
            SELECT company_id, position_count, weight_pct, value_usd, is_uncertain
            FROM company_exposures_as_of('2019-12-31') ORDER BY company_id
        """).fetchall()

    def test_share_classes_and_repeated_identifier_rows(self):
        self.position("1", 2, LEI, "02079K305")
        self.position("2", 3, LEI.lower(), "02079K107")
        self.db.execute("""
            INSERT INTO identifiers VALUES
                ('2019Q4','1','US02079K3059',NULL), ('2019Q4','1',NULL,'GOOGL'),
                ('2019Q4','2','US02079K1079','GOOG')
        """)
        self.assertEqual(self.companies(), [(f"LEI:{LEI}", 2, Decimal("5"), Decimal("50"), False)])
        with redirect_stdout(StringIO()) as output:
            report(self.db, date(2019, 12, 31), "AAA", None, 10)
        self.assertIn("5.000000%", output.getvalue())

    def test_misreported_stock_weight_keeps_both_values_and_blocks_optimization(self):
        self.position("1", 100, LEI)
        self.db.execute("UPDATE fund_reported_holding SET percentage=1")
        self.assertEqual(self.db.execute("""
            SELECT reported_weight_pct, calculated_weight_pct, weight_pct, weight_mismatch
            FROM position_matches_as_of('2019-12-31')
        """).fetchone(), (1, 100, 100, True))
        self.assertEqual(self.db.execute("""
            SELECT optimization_eligible, optimization_exclusion, max_weight_difference_pp
            FROM validated_as_of('2019-12-31')
        """).fetchone(), (False, "weight_mismatch", 99))
        self.db.execute("UPDATE fund_reported_holding SET percentage=99.99")
        self.assertEqual(self.db.execute("""
            SELECT optimization_eligible, weight_mismatches FROM validated_as_of('2019-12-31')
        """).fetchone(), (True, 0))

    def test_nested_evidence_and_uncertain_weight_recheck_screen(self):
        self.position("1", 96, cusip="02079K305")
        self.position("2", 2, cusip="922908363")
        self.position("3", 2, cusip="922908363")
        self.db.execute("UPDATE fund_reported_holding SET issuer_title='ETF' WHERE holding_id='2'")
        self.assertEqual(self.db.execute("""
            SELECT direct_pct, nested_pct, uncertain_weight_pct, optimization_exclusion
            FROM validated_as_of('2019-12-31')
        """).fetchone(), (96, 4, 96, "material_nested_funds"))

    def test_missing_new_screen_cannot_reuse_an_older_classification(self):
        self.db.execute("DELETE FROM filing_history WHERE archive_period='2020Q1'")
        self.db.execute("INSERT INTO periods VALUES (DATE '2020-03-31')")
        self.assertTrue(self.db.execute("FROM eligible_as_of('2020-03-30')").fetchall())
        self.assertFalse(self.db.execute("FROM eligible_as_of('2020-03-31')").fetchall())

    def test_unknowns_do_not_merge_by_name_or_ticker(self):
        self.position("1", lei="N/A", cusip="000000000")
        self.position("2", lei="0" * 20, cusip="XXXXXXXXX")
        self.db.execute("""
            INSERT INTO identifiers VALUES
                ('2019Q4','1',NULL,'XYZ'), ('2019Q4','2','US0000000000','XYZ')
        """)
        rows = self.companies()
        self.assertEqual([row[0] for row in rows], ["UNRESOLVED:2019Q4:A:1", "UNRESOLVED:2019Q4:A:2"])
        self.assertTrue(all(row[-1] for row in rows))

    def test_security_and_prefix_evidence_with_no_future_lookahead(self):
        self.position("1", cusip="02079K305")
        self.position("2", pct=3)
        self.position("1", lei=LEI, cusip="02079K305", accession="B")
        self.db.execute("""
            INSERT INTO identifiers VALUES ('2019Q4','2','US02079K1079',NULL),
                                           ('2020Q1','1','US1234567890',NULL)
        """)
        self.assertEqual(self.companies(), [("CUSIP6:02079K", 2, 5, 50, True)])
        self.position("3", lei=LEI, cusip="02079K305")
        self.assertEqual(self.companies(), [(f"LEI:{LEI}", 3, 7, 70, True)])
        methods = self.db.execute("""
            SELECT match_method FROM position_matches_as_of('2019-12-31') ORDER BY holding_id
        """).fetchall()
        self.assertEqual(methods, [("security_to_lei",), ("prefix_to_lei",), ("reported_lei",)])

    def test_conflicting_evidence_is_quarantined(self):
        self.position("1", lei=LEI, cusip="02079K305")
        self.position("2", lei=OTHER, cusip="02079K305")
        self.position("3", cusip="02079K305")
        self.position("4", lei=LEI, cusip="02079K107")
        self.db.execute("INSERT INTO identifiers VALUES ('2019Q4','4','US02079K3059',NULL)")
        self.assertEqual(len(self.companies()), 4)
        self.assertEqual(self.db.execute("""
            SELECT count(*) FROM position_matches_as_of('2019-12-31')
            WHERE is_uncertain AND match_method='conflict'
        """).fetchone(), (4,))

    def test_instrument_buckets_and_missing_percentage(self):
        self.position("1", lei=LEI)
        self.position("2", asset="STIV", issuer_type="RF")
        self.position("3", derivative="FUT")
        self.position("4", asset="DBT")
        self.position("5", issuer_type="RF")
        self.position("6", payoff="Short")
        self.position("7", currency="EUR")
        self.db.execute("UPDATE fund_reported_info SET cash_not_rptd_in_c_or_d = 10")
        self.db.execute("UPDATE fund_reported_holding SET percentage = NULL WHERE holding_id='1'")
        rows = self.db.execute("""
            SELECT instrument, weight_pct FROM position_matches_as_of('2019-12-31')
            WHERE company_id IS NULL
        """).fetchall()
        self.assertEqual(dict(rows), {"cash": 1, "cash_equivalent": 2, "derivative": 2,
                                      "nested_fund": 2, "other_instrument": 2, "not_long": 2, "non_usd": 2})
        self.assertEqual(self.companies(), [(f"LEI:{LEI}", 1, 2, 20, False)])

    def test_nested_etf_reported_as_corporate_stock(self):
        self.position("1", cusip="922908363")
        self.position("2", cusip="922908363")
        self.db.execute("UPDATE fund_reported_holding SET issuer_title='S&P 500 ETF' WHERE holding_id='1'")
        self.assertEqual(self.companies(), [])
        self.assertEqual(self.db.execute("""
            SELECT count(*) FROM position_matches_as_of('2019-12-31') WHERE instrument='nested_fund'
        """).fetchone(), (2,))
