-- Both screening and historical decisions use the same availability rule.
-- An explicit override with a blank date withholds the report.
CREATE MACRO published_on(filed, override_key, override_date) AS
    CASE WHEN override_key IS NOT NULL THEN override_date ELSE filed END;

CREATE MACRO derivative_position(asset, category) AS
    coalesce(asset LIKE 'D%' AND asset <> 'DBT', false)
    OR coalesce(upper(trim(category)) NOT IN ('', 'N/A'), false);

CREATE MACRO nested_position(asset, kind, issuer, title) AS
    coalesce(asset <> 'STIV' AND kind IN ('RF', 'PF'), false)
    OR coalesce(asset = 'EC' AND regexp_matches(concat_ws(' ', issuer, title),
        '\b(ETFs?|exchange[- ]traded funds?)\b', 'i'), false);

CREATE MACRO has_direct_id(cusip_code, lei_code) AS
    coalesce(regexp_full_match(upper(trim(cusip_code)), '[A-Z0-9*@#]{8}[0-9]')
        AND left(upper(trim(cusip_code)), 6) NOT IN ('000000', 'XXXXXX'), false)
    OR coalesce(regexp_full_match(upper(trim(lei_code)), '[A-Z0-9]{18}[0-9]{2}')
        AND trim(lei_code) <> '00000000000000000000', false);
