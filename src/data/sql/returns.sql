-- One decision-date record per screened share class. Portfolio positions and
-- returns must be reduced independently before joining a multi-class filing.
WITH matched AS (
    SELECT archive_period, accession_number, class_id, count(*) AS class_rows,
           min(monthly_total_return_id) AS return_id,
           min(monthly_total_return1) AS m1, min(monthly_total_return2) AS m2,
           min(monthly_total_return3) AS m3
    FROM monthly_total_return
    WHERE archive_period = $period
    GROUP BY archive_period, accession_number, class_id
)
SELECT e.archive_period, e.screen_date AS decision_date, e.ticker, e.series_id, e.class_id,
       e.accession_number, e.holdings_date, e.public_release_date, e.version_number,
       e.positions, e.uncertain_positions, e.uncertain_weight_pct, e.stock_weight_pct,
       e.weight_mismatches, e.max_weight_difference_pp, e.nested_pct, e.direct_pct, e.us_pct,
       e.other_pct, e.futures_pct, e.optimization_eligible, e.optimization_exclusion,
       e.optimization_eligible AS holdings_usable,
       coalesce(m.class_rows, 0) AS class_rows,
       CASE WHEN m.class_rows = 1 THEN m.return_id END AS return_id,
       CASE WHEN m.class_rows = 1 THEN m.m1 END AS m1,
       CASE WHEN m.class_rows = 1 THEN m.m2 END AS m2,
       CASE WHEN m.class_rows = 1 THEN m.m3 END AS m3
FROM validated_as_of($cutoff, [$period]) e
LEFT JOIN matched m USING (archive_period, accession_number, class_id)
WHERE e.screen_date = $cutoff AND e.archive_period = $period
