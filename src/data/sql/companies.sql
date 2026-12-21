-- Build identifier evidence only from reports visible on the decision date.
-- A series has one portfolio even if more than one class passed the screen.
CREATE MACRO position_matches_as_of(decision_date, extra_series := NULL, source_periods := NULL,
                                   display_accessions := NULL) AS TABLE
WITH selected AS MATERIALIZED (
    SELECT DISTINCT archive_period, accession_number, series_id, holdings_date,
           public_release_date, net_assets
    FROM eligible_as_of(decision_date)
    UNION
    SELECT archive_period, accession_number, series_id, holdings_date,
           public_release_date, net_assets
    FROM filings_as_of(decision_date)
    WHERE series_id = extra_series OR list_contains(display_accessions, accession_number)
), positions AS MATERIALIZED (
    SELECT s.*, h.holding_id, h.issuer_name, h.issuer_title, h.asset_cat,
           upper(trim(h.issuer_lei)) AS issuer_lei, upper(trim(h.issuer_cusip)) AS issuer_cusip,
           h.currency_code, h.currency_value, h.percentage, h.investment_country,
           CASE
               WHEN derivative_position(h.asset_cat, h.derivative_cat) THEN 'derivative'
               WHEN h.asset_cat = 'STIV' THEN 'cash_equivalent'
               WHEN h.asset_cat = 'CASH' THEN 'cash'
               WHEN nested_position(h.asset_cat, h.issuer_type, h.issuer_name, h.issuer_title)
                    THEN 'nested_fund'
               WHEN h.asset_cat IS DISTINCT FROM 'EC' THEN 'other_instrument'
               WHEN upper(h.payoff_profile) IS DISTINCT FROM 'LONG' THEN 'not_long'
               WHEN h.currency_code IS DISTINCT FROM 'USD' THEN 'non_usd'
               WHEN coalesce(h.issuer_type, '') NOT IN ('CORP', 'OTHER') THEN 'other_issuer'
               WHEN h.currency_value <= 0 THEN 'nonpositive_position'
               ELSE 'stock'
           END AS instrument
    FROM selected s JOIN fund_reported_holding h USING (archive_period, accession_number)
    WHERE source_periods IS NULL OR list_contains(source_periods, h.archive_period)
    UNION ALL
    SELECT s.*, NULL, 'Cash outside reported holdings', NULL, 'CASH',
           NULL, NULL, 'USD', f.cash_not_rptd_in_c_or_d, NULL, NULL, 'cash'
    FROM selected s JOIN fund_reported_info f USING (archive_period, accession_number)
    WHERE f.cash_not_rptd_in_c_or_d <> 0
      AND (source_periods IS NULL OR list_contains(source_periods, f.archive_period))
), security_ids AS (
    SELECT i.archive_period, i.holding_id,
           CASE WHEN regexp_full_match(upper(trim(i.identifier_isin)), '[A-Z]{2}[A-Z0-9]{9}[0-9]')
                 AND substr(upper(trim(i.identifier_isin)), 3, 9) NOT IN ('000000000', 'XXXXXXXXX')
                THEN upper(trim(i.identifier_isin)) END AS isin,
           nullif(upper(trim(i.identifier_ticker)), '') AS symbol
    FROM identifiers i SEMI JOIN positions p USING (archive_period, holding_id)
    WHERE source_periods IS NULL OR list_contains(source_periods, i.archive_period)
), identifiers_by_holding AS (
    SELECT archive_period, holding_id, min(isin) AS isin, count(DISTINCT isin) AS isin_count,
           string_agg(DISTINCT symbol, ', ' ORDER BY symbol) AS security_tickers
    FROM security_ids GROUP BY archive_period, holding_id
), normalized AS (
    SELECT p.*, i.isin, i.isin_count, i.security_tickers,
           CASE WHEN regexp_full_match(issuer_lei, '[A-Z0-9]{18}[0-9]{2}')
                 AND issuer_lei <> '00000000000000000000' THEN issuer_lei END AS lei,
           CASE WHEN regexp_full_match(issuer_cusip, '[A-Z0-9*@#]{8}[0-9]')
                 AND left(issuer_cusip, 6) NOT IN ('000000', 'XXXXXX')
                THEN issuer_cusip END AS reported_cusip,
           CASE WHEN left(isin, 2) IN ('US', 'CA') AND substr(isin, 3, 6) NOT IN ('000000', 'XXXXXX')
                 AND regexp_full_match(substr(isin, 11, 1), '[0-9]')
                THEN substr(isin, 3, 9) END AS isin_cusip
    FROM positions p LEFT JOIN identifiers_by_holding i USING (archive_period, holding_id)
), security_keys AS (
    SELECT *, coalesce(reported_cusip, isin_cusip) AS cusip,
           left(coalesce(reported_cusip, isin_cusip), 6) AS issuer_prefix,
           coalesce(isin_count > 1, false) OR coalesce(reported_cusip <> isin_cusip, false)
               AS conflicting_security
    FROM normalized
), keyed AS MATERIALIZED (
    -- The same ETF may be reported as a corporate stock by another filer.
    -- Only propagate fund evidence on an exact security, never an issuer prefix.
    SELECT k.* EXCLUDE (instrument),
           CASE WHEN k.instrument = 'stock' AND n.cusip IS NOT NULL
                THEN 'nested_fund' ELSE k.instrument END AS instrument
    FROM security_keys k LEFT JOIN (
        SELECT DISTINCT cusip FROM security_keys
        WHERE instrument = 'nested_fund' AND asset_cat = 'EC' AND NOT conflicting_security
    ) n USING (cusip)
), anchors AS (
    SELECT DISTINCT lei, cusip, isin, issuer_prefix FROM keyed
    WHERE instrument = 'stock' AND lei IS NOT NULL AND NOT conflicting_security
), by_cusip AS (
    SELECT cusip, min(lei) AS cusip_lei, count(DISTINCT lei) AS cusip_count
    FROM anchors GROUP BY cusip
), by_isin AS (
    SELECT isin, min(lei) AS isin_lei, count(DISTINCT lei) AS lei_count
    FROM anchors GROUP BY isin
), by_prefix AS (
    SELECT issuer_prefix, min(lei) AS prefix_lei, count(DISTINCT lei) AS prefix_count
    FROM anchors GROUP BY issuer_prefix
), resolved AS (
    SELECT k.*, coalesce(lei, cusip_lei, isin_lei, prefix_lei) AS inferred_lei,
           CASE
               WHEN instrument <> 'stock' THEN 'excluded'
               WHEN conflicting_security OR cusip_count > 1 OR lei_count > 1
                 OR cusip_lei <> isin_lei THEN 'conflict'
               WHEN lei IS NOT NULL THEN 'reported_lei'
               WHEN cusip_lei IS NOT NULL OR isin_lei IS NOT NULL THEN 'security_to_lei'
               WHEN prefix_count > 1 THEN 'conflict'
               WHEN prefix_lei IS NOT NULL THEN 'prefix_to_lei'
               WHEN issuer_prefix IS NOT NULL THEN 'cusip_prefix'
               WHEN isin IS NOT NULL THEN 'isin_only'
               ELSE 'unknown'
           END AS match_method
    FROM keyed k
    LEFT JOIN by_cusip USING (cusip)
    LEFT JOIN by_isin USING (isin)
    LEFT JOIN by_prefix USING (issuer_prefix)
)
SELECT archive_period, accession_number, series_id, holdings_date, public_release_date,
       holding_id, instrument, asset_cat, issuer_name, issuer_title, issuer_lei, issuer_cusip,
       isin, isin_count, security_tickers, currency_code, currency_value, investment_country,
       percentage, percentage AS reported_weight_pct,
       CASE WHEN net_assets > 0 AND currency_code = 'USD' THEN
           cast(100 * (currency_value / net_assets) AS DECIMAL(36,12)) END AS calculated_weight_pct,
       abs(percentage - calculated_weight_pct) AS weight_difference_pp,
       coalesce(weight_difference_pp > weight_tolerance(), false) AS weight_mismatch,
       coalesce(calculated_weight_pct, percentage) AS weight_pct,
       match_method, match_method NOT IN ('reported_lei', 'excluded') AS is_uncertain,
       CASE
           WHEN match_method = 'excluded' THEN NULL
           WHEN match_method IN ('unknown', 'conflict')
               THEN concat('UNRESOLVED:', archive_period, ':', accession_number, ':', holding_id)
           WHEN inferred_lei IS NOT NULL THEN 'LEI:' || inferred_lei
           WHEN issuer_prefix IS NOT NULL THEN 'CUSIP6:' || issuer_prefix
           ELSE 'ISIN:' || isin
       END AS company_id
FROM resolved;

CREATE MACRO aggregate_companies(positions_table) AS TABLE
    SELECT archive_period, accession_number, series_id, holdings_date, public_release_date,
           company_id, min(issuer_name) AS company_name, count(*) AS position_count,
           bool_or(is_uncertain) AS is_uncertain, bool_or(weight_mismatch) AS weight_mismatch,
           CASE WHEN count(currency_value) = count(*) THEN sum(currency_value) END AS value_usd,
           CASE WHEN count(weight_pct) = count(*) THEN sum(weight_pct) END AS weight_pct
    FROM query_table(positions_table)
    WHERE instrument = 'stock'
    GROUP BY archive_period, accession_number, series_id, holdings_date, public_release_date, company_id;

CREATE MACRO company_exposures_as_of(decision_date, extra_series := NULL, source_periods := NULL,
                                    display_accessions := NULL) AS TABLE
    WITH matched AS (
        FROM position_matches_as_of(decision_date, extra_series, source_periods, display_accessions)
    )
    FROM aggregate_companies('matched');
