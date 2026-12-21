-- Recheck each portfolio after exact-security evidence has identified nested
-- funds. Aggregate once per accession before joining the share classes.
CREATE MACRO assessed_holdings_as_of(cutoff, source_periods, display_accessions) AS TABLE
WITH classified AS (
    SELECT *, instrument = 'stock' AS stock,
           stock AND has_direct_id(issuer_cusip, issuer_lei) AS direct
    FROM position_matches_as_of(cutoff, NULL, source_periods, display_accessions)
), totals AS (
    SELECT archive_period, accession_number, countif(stock) AS positions,
           countif(stock AND is_uncertain) AS uncertain_positions,
           sum(CASE WHEN stock AND is_uncertain THEN weight_pct ELSE 0 END) AS uncertain_weight_pct,
           countif(stock AND weight_mismatch) AS weight_mismatches,
           max(weight_difference_pp) FILTER (WHERE stock) AS max_weight_difference_pp,
           countif(stock AND (calculated_weight_pct IS NULL OR calculated_weight_pct < 0
                              OR percentage < 0)) AS bad_weights,
           sum(weight_pct) FILTER (WHERE stock) AS stock_weight_pct,
           sum(CASE WHEN direct THEN currency_value ELSE 0 END) AS direct_value,
           sum(CASE WHEN direct AND investment_country = 'US' THEN currency_value ELSE 0 END) AS us_value,
           sum(CASE WHEN instrument = 'nested_fund' THEN abs(currency_value) ELSE 0 END) AS nested_value,
           sum(CASE WHEN direct OR instrument IN ('cash_equivalent','derivative')
                    OR holding_id IS NULL THEN 0 ELSE abs(currency_value) END) AS other_value
    FROM classified GROUP BY archive_period, accession_number
), measured AS (
    SELECT e.*, coalesce(t.positions, 0) AS positions,
           coalesce(t.uncertain_positions, 0) AS uncertain_positions,
           t.uncertain_weight_pct, t.stock_weight_pct, t.weight_mismatches,
           t.max_weight_difference_pp, t.bad_weights,
           100 * (direct_value / nullif(e.net_assets, 0)) AS direct_pct,
           100 * (us_value / nullif(e.net_assets, 0)) AS us_pct,
           100 * (nested_value / nullif(e.net_assets, 0)) AS nested_pct,
           100 * (other_value / nullif(e.net_assets, 0)) AS other_pct
    FROM screened_as_of(cutoff) e
    LEFT JOIN totals t USING (archive_period, accession_number)
    WHERE (source_periods IS NULL OR list_contains(source_periods, e.archive_period))
      AND (e.screen_status = 'eligible' OR list_contains(display_accessions, e.accession_number))
)
SELECT *, CASE
    WHEN net_assets IS NULL OR net_assets <= 0 THEN 'invalid_net_assets'
    WHEN weight_mismatches > 0 THEN 'weight_mismatch'
    WHEN nested_pct > {max_nested} THEN 'material_nested_funds'
    WHEN positions = 0 OR bad_weights > 0 OR stock_weight_pct IS NULL THEN 'invalid_holdings'
    WHEN futures_pct IS NULL OR futures_pct > {max_futures} THEN 'unverified_or_material_futures'
    WHEN stock_weight_pct + futures_pct > {max_equity} THEN 'excess_equity_exposure'
    WHEN direct_pct < {min_direct} THEN 'insufficient_direct_equity'
    WHEN us_pct < {min_us} THEN 'insufficient_us_equity'
    WHEN other_pct + futures_pct > {max_other} THEN 'material_unmeasured_exposure'
END AS holdings_error,
CASE WHEN screen_status = 'eligible' THEN holdings_error
     ELSE coalesce(screen_reason, 'excluded') END AS optimization_exclusion,
optimization_exclusion IS NULL AS optimization_eligible
FROM measured;

-- Research and optimization never include the additional inspection filings.
CREATE MACRO validated_as_of(cutoff, source_periods := NULL) AS TABLE
    FROM assessed_holdings_as_of(cutoff, source_periods, NULL);
