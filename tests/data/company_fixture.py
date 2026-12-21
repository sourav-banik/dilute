"""Reusable dated N-PORT filings backed by in-memory DuckDB."""

import unittest

import duckdb

from src.data.history import install_views

LEI = "5493006MHB84DD0ZWV18"
OTHER = "5493000C01ZX7D35SD85"


class CompanyFixture(unittest.TestCase):
    def setUp(self):
        self.db = duckdb.connect()
        self.addCleanup(self.db.close)
        self.db.execute("""
            CREATE TABLE submission AS
            SELECT '2019Q4' archive_period, 'A' accession_number, DATE '2019-09-30' report_date,
                   DATE '2019-11-27' filing_date, 'NPORT-P' sub_type
            UNION ALL SELECT '2020Q1', 'B', DATE '2019-12-31', DATE '2020-02-12', 'NPORT-P';
            CREATE TABLE fund_reported_info AS
            SELECT archive_period, accession_number, 'S1' series_id, 'Index' series_name,
                   1000 net_assets, 0 cash_not_rptd_in_c_or_d FROM submission;
            CREATE TABLE release_dates(accession_number VARCHAR, public_release_date DATE);
            CREATE TABLE periods AS SELECT DATE '2019-12-31' quarter_end;
            CREATE TABLE universe_history AS
            SELECT archive_period, accession_number, series_id, 'C1' class_id, 'AAA' ticker,
                   DATE '2019-12-31' as_of, DATE '2019-07-09' snapshot_date, 'eligible' status,
                   '' market, '' size, '' style, '' sector, '' equal_weight, 0 futures_pct,
                   NULL::VARCHAR reason, 'class_name' etf_evidence, 0 unsupported_derivatives,
                   0 short_positions, 0 missing_values
            FROM fund_reported_info WHERE accession_number = 'A';
            CREATE TABLE fund_reported_holding(
                archive_period VARCHAR, accession_number VARCHAR, holding_id VARCHAR,
                issuer_name VARCHAR, issuer_title VARCHAR, asset_cat VARCHAR,
                issuer_lei VARCHAR, issuer_cusip VARCHAR, currency_code VARCHAR,
                currency_value DECIMAL(36,12), percentage DECIMAL(36,12),
                derivative_cat VARCHAR, payoff_profile VARCHAR, issuer_type VARCHAR, investment_country VARCHAR
            );
            CREATE TABLE identifiers(
                archive_period VARCHAR, holding_id VARCHAR, identifier_isin VARCHAR, identifier_ticker VARCHAR
            );
            CREATE TABLE monthly_total_return(archive_period VARCHAR, accession_number VARCHAR, class_id VARCHAR);
        """)
        install_views(self.db)

    def position(self, key, pct=2, lei=None, cusip=None, asset="EC", issuer_type="CORP",
                 derivative=None, payoff="Long", currency="USD", accession="A"):
        period = "2019Q4" if accession == "A" else "2020Q1"
        self.db.execute("""
            INSERT INTO fund_reported_holding VALUES (?, ?, ?, 'Same name', 'Title', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'US')
        """, [period, accession, key, asset, lei, cusip, currency, pct * 10, pct,
              derivative, payoff, issuer_type])

    def add_purchase_fund(self):
        self.position("1", 12, LEI)
        for i in range(10):
            self.position(str(i + 2), 8.8, cusip=f"12345{i}001")
        self.db.execute("""
            INSERT INTO filing_history
            SELECT * REPLACE ('C' AS accession_number, 'S2' AS series_id)
            FROM filing_history WHERE accession_number = 'A';
            INSERT INTO universe_history
            SELECT * REPLACE ('C' AS accession_number, 'S2' AS series_id, 'C2' AS class_id, 'BBB' AS ticker)
            FROM universe_history;
            INSERT INTO fund_reported_holding
            SELECT * REPLACE ('C' AS accession_number, 'B' || holding_id AS holding_id,
                              100 AS currency_value, 10 AS percentage)
            FROM fund_reported_holding WHERE holding_id <> '1';
        """)

    def omit_one_company(self):
        """Simulate partial exposure data after holdings validation."""
        self.db.execute("""
            CREATE OR REPLACE MACRO company_exposures_as_of(d, s, p, a) AS TABLE
            WITH matched AS (FROM position_matches_as_of(d, s, p, a))
            SELECT * FROM aggregate_companies('matched')
            WHERE accession_number <> 'C' OR company_id <> (
                SELECT min(company_id) FROM matched WHERE accession_number = 'C'
            )
        """)
