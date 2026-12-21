-- One filing per series within this SEC release, using the quarter-end cutoff.
-- Aggregate classes and holdings independently to keep multi-class NAV intact.
WITH latest AS (
    SELECT f.ACCESSION_NUMBER, f.SERIES_ID, f.SERIES_NAME, f.NET_ASSETS,
           s.FILING_DATE, s.REPORT_DATE
    FROM FUND_REPORTED_INFO f JOIN SUBMISSION s USING (ACCESSION_NUMBER)
    LEFT JOIN release_dates r ON r.accession_number = s.accession_number
    WHERE s.SUB_TYPE IN ('NPORT-P', 'NPORT-P/A') AND s.REPORT_DATE <= s.FILING_DATE
      AND published_on(s.filing_date, r.accession_number, r.public_release_date)
          BETWEEN s.filing_date AND ?
    QUALIFY row_number() OVER (
        PARTITION BY coalesce(nullif(f.SERIES_ID, 'N/A'), f.ACCESSION_NUMBER)
        ORDER BY s.REPORT_DATE DESC NULLS LAST, s.FILING_DATE DESC,
                 (s.SUB_TYPE = 'NPORT-P/A') DESC,
                 published_on(s.filing_date, r.accession_number, r.public_release_date) DESC,
                 f.ACCESSION_NUMBER DESC
    ) = 1
), classes AS (
    SELECT ACCESSION_NUMBER, list(DISTINCT CLASS_ID) AS class_ids
    FROM MONTHLY_TOTAL_RETURN GROUP BY ACCESSION_NUMBER
), positions AS (
    SELECT h.ACCESSION_NUMBER, h.CURRENCY_VALUE AS amount,
           h.ASSET_CAT, h.ISSUER_TYPE, h.INVESTMENT_COUNTRY, upper(h.PAYOFF_PROFILE) AS payoff,
           derivative_position(h.asset_cat, h.derivative_cat) AS is_derivative,
           nested_position(h.asset_cat, h.issuer_type, h.issuer_name, h.issuer_title) AS nested,
           CASE WHEN h.DERIVATIVE_CAT = 'FUT' AND fut.valid_long
                THEN fut.notional END AS future_notional,
           coalesce(h.ASSET_CAT = 'EC' AND h.ISSUER_TYPE IN ('CORP', 'OTHER')
               AND upper(h.PAYOFF_PROFILE) = 'LONG' AND h.CURRENCY_CODE = 'USD'
               AND NOT is_derivative AND NOT nested AND h.CURRENCY_VALUE > 0
               AND has_direct_id(h.issuer_cusip, h.issuer_lei), false) AS direct
    FROM FUND_REPORTED_HOLDING h LEFT JOIN futures fut USING (HOLDING_ID)
), totals AS (
    SELECT ACCESSION_NUMBER, count(*) AS positions,
           count(*) FILTER (WHERE amount IS NULL) AS missing_values,
           count(*) FILTER (WHERE payoff = 'SHORT' OR (amount < 0 AND NOT is_derivative)) AS short_positions,
           count(*) FILTER (WHERE is_derivative AND future_notional IS NULL) AS unsupported_derivatives,
           sum(coalesce(future_notional, 0)) AS futures_value,
           sum(CASE WHEN direct THEN amount ELSE 0 END) AS direct_value,
           sum(CASE WHEN direct AND INVESTMENT_COUNTRY = 'US' THEN amount ELSE 0 END) AS us_value,
           sum(CASE WHEN nested THEN abs(amount) ELSE 0 END) AS nested_value,
           sum(CASE WHEN direct OR ASSET_CAT = 'STIV' OR is_derivative THEN 0
                    ELSE abs(amount) END) AS other_value
    FROM positions GROUP BY ACCESSION_NUMBER
)
SELECT l.SERIES_ID AS series_id, l.SERIES_NAME AS filing_name, l.ACCESSION_NUMBER AS accession,
       l.FILING_DATE AS filing_date, l.REPORT_DATE AS report_date, l.NET_ASSETS AS net_assets,
       c.class_ids, t.positions, t.missing_values, t.short_positions, t.unsupported_derivatives,
       100.0 * (direct_value / nullif(l.NET_ASSETS, 0)) AS direct_pct,
       100.0 * (us_value / nullif(l.NET_ASSETS, 0)) AS us_pct,
       100.0 * (nested_value / nullif(l.NET_ASSETS, 0)) AS nested_pct,
       100.0 * (other_value / nullif(l.NET_ASSETS, 0)) AS other_pct,
       100.0 * (futures_value / nullif(l.NET_ASSETS, 0)) AS futures_pct
FROM latest l
LEFT JOIN classes c USING (ACCESSION_NUMBER)
LEFT JOIN totals t USING (ACCESSION_NUMBER)
