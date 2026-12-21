-- Keep the archive quarter, portfolio date and public date independent.
-- Only NPORT-P forms and their public amendments enter decision queries.
CREATE TABLE filing_history AS
WITH dated AS (
    SELECT s.archive_period, s.accession_number, f.series_id, f.series_name,
           f.net_assets, s.report_date AS holdings_date, s.filing_date,
           s.sub_type, s.sub_type = 'NPORT-P/A' AS is_amendment,
           CASE WHEN s.sub_type IN ('NPORT-P', 'NPORT-P/A') THEN
                published_on(s.filing_date, r.accession_number, r.public_release_date)
           END AS public_release_date,
           CASE WHEN s.sub_type IS NULL OR s.sub_type NOT IN ('NPORT-P', 'NPORT-P/A')
                     THEN 'not_public_report'
                WHEN r.accession_number IS NOT NULL THEN 'override'
                ELSE 'filing_date_proxy'
           END AS release_basis
    FROM submission s
    LEFT JOIN fund_reported_info f USING (archive_period, accession_number)
    LEFT JOIN release_dates r USING (accession_number)
), validated AS (
    SELECT *, CASE
        WHEN release_basis = 'not_public_report' THEN 'not_public_report'
        WHEN series_id IS NULL OR upper(trim(series_id)) IN ('', 'N/A', 'NONE', 'NULL')
             THEN 'missing_series'
        WHEN holdings_date IS NULL OR filing_date IS NULL OR public_release_date IS NULL
             THEN 'missing_date'
        WHEN holdings_date > filing_date OR filing_date > public_release_date
             THEN 'invalid_date_order'
    END AS exclusion_reason
    FROM dated
)
SELECT *, CASE WHEN exclusion_reason IS NULL THEN row_number() OVER (
    PARTITION BY series_id, holdings_date, exclusion_reason
    ORDER BY public_release_date, filing_date, is_amendment, accession_number
) END AS version_number
FROM validated;

-- Filter first. Neither a later correction nor a newer, still private report
-- can displace the version an investor could see on the decision date.
CREATE MACRO reports_as_of(decision_date) AS TABLE
    SELECT * FROM filing_history
    WHERE exclusion_reason IS NULL AND public_release_date <= decision_date::DATE
    QUALIFY row_number() OVER (
        PARTITION BY series_id, holdings_date
        ORDER BY filing_date DESC, is_amendment DESC, public_release_date DESC,
                 accession_number DESC
    ) = 1;

CREATE MACRO filings_as_of(decision_date) AS TABLE
    SELECT * FROM reports_as_of(decision_date)
    QUALIFY row_number() OVER (
        PARTITION BY series_id ORDER BY holdings_date DESC
    ) = 1;

CREATE MACRO holdings_as_of(decision_date) AS TABLE
    SELECT f.series_id, f.holdings_date, f.public_release_date, f.version_number, h.*
    FROM filings_as_of(decision_date) f
    JOIN fund_reported_holding h USING (archive_period, accession_number);

CREATE MACRO identifiers_as_of(decision_date) AS TABLE
    SELECT h.series_id, h.accession_number, i.*
    FROM holdings_as_of(decision_date) h
    JOIN identifiers i USING (archive_period, holding_id);

CREATE MACRO returns_as_of(decision_date) AS TABLE
    SELECT f.series_id, f.holdings_date, f.public_release_date, r.*
    FROM filings_as_of(decision_date) f
    JOIN monthly_total_return r USING (archive_period, accession_number);

-- Never apply a later quarter's classification or an old filing's eligibility
-- to a different revision. A new, unscreened filing has no eligibility yet.
CREATE MACRO screened_as_of(decision_date) AS TABLE
    SELECT f.*, e.ticker, e.class_id, e.as_of AS screen_date, e.snapshot_date,
           e.market, e.size, e.style, e.sector, e.equal_weight, e.futures_pct,
           e.status AS screen_status, e.reason AS screen_reason, e.etf_evidence,
           e.unsupported_derivatives, e.short_positions, e.missing_values
    FROM filings_as_of(decision_date) f
    JOIN universe_history e USING (archive_period, series_id, accession_number)
    WHERE e.snapshot_date <= decision_date::DATE
      AND e.as_of <= decision_date::DATE
      -- Never silently fall back to a previous screen when a refresh fails.
      AND e.as_of = (SELECT max(quarter_end) FROM periods WHERE quarter_end <= decision_date::DATE);

CREATE MACRO eligible_as_of(decision_date) AS TABLE
    FROM screened_as_of(decision_date) WHERE screen_status = 'eligible';
