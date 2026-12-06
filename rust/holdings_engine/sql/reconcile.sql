-- holdings-engine:statement normalize_stock_code
CREATE OR REPLACE TEMP MACRO normalize_stock_code(value) AS
    CASE
        WHEN TRIM(COALESCE(value, '')) = '' THEN ''
        WHEN CONTAINS(UPPER(TRIM(value)), '.') THEN
            SPLIT_PART(UPPER(TRIM(value)), '.', 1) || '.' ||
            CASE SPLIT_PART(UPPER(TRIM(value)), '.', 2)
                WHEN 'XSHG' THEN 'SH'
                WHEN 'XSHE' THEN 'SZ'
                ELSE SPLIT_PART(UPPER(TRIM(value)), '.', 2)
            END
        WHEN REGEXP_MATCHES(UPPER(TRIM(value)), '^(SH|SZ|BJ)[0-9]{6}$') THEN
            SUBSTR(UPPER(TRIM(value)), 3) || '.' || SUBSTR(UPPER(TRIM(value)), 1, 2)
        WHEN STARTS_WITH(TRIM(value), '6') THEN TRIM(value) || '.SH'
        WHEN STARTS_WITH(TRIM(value), '0') OR STARTS_WITH(TRIM(value), '3') THEN TRIM(value) || '.SZ'
        WHEN STARTS_WITH(TRIM(value), '4') OR STARTS_WITH(TRIM(value), '8') OR STARTS_WITH(TRIM(value), '9') THEN TRIM(value) || '.BJ'
        ELSE UPPER(TRIM(value))
    END;

-- holdings-engine:statement normalize_fund_code
CREATE OR REPLACE TEMP MACRO normalize_fund_code(value) AS
    CASE
        WHEN TRIM(COALESCE(value, '')) = '' THEN ''
        WHEN CONTAINS(UPPER(TRIM(value)), '.') THEN UPPER(TRIM(value))
        WHEN REGEXP_MATCHES(TRIM(value), '^[0-9]{1,6}$') THEN LPAD(TRIM(value), 6, '0') || '.OF'
        ELSE UPPER(TRIM(value))
    END;

-- holdings-engine:statement parse_number
CREATE OR REPLACE TEMP MACRO parse_number(value) AS
    COALESCE(
        TRY_CAST(REPLACE(REPLACE(TRIM(COALESCE(value, '')), ',', ''), '%', '') AS DOUBLE),
        0.0
    );

-- holdings-engine:statement simplified_product_name
CREATE OR REPLACE TEMP MACRO simplified_product_name(value) AS
    CASE
        WHEN TRIM(COALESCE(value, '')) = '' THEN ''
        ELSE COALESCE(
            NULLIF(
                REGEXP_REPLACE(
                    REGEXP_REPLACE(
                        REGEXP_REPLACE(
                            REGEXP_REPLACE(
                                UPPER(TRIM(value)),
                                '\\s+',
                                '',
                                'g'
                            ),
                            '[-_/]',
                            '',
                            'g'
                        ),
                        '[（(](A|B|C|D|E|F|H|I|Y)(类|份额)?[）)]$',
                        ''
                    ),
                    '(^|[^A-Z])(人民币)?(A|B|C|D|E|F|H|I|Y)(类|份额)?$',
                    '\1'
                ),
                ''
            ),
            TRIM(value)
        )
    END;

-- holdings-engine:statement strip_product_suffixes
CREATE OR REPLACE TEMP MACRO strip_product_suffixes(value) AS
    COALESCE(
        NULLIF(
            REGEXP_REPLACE(
                value,
                '(型证券投资基金|证券投资基金|基金中基金|混合型|混合|股票型|股票|债券型|债券|指数型|指数|灵活配置|发起式|联接|基金|LOF)',
                '',
                'g'
            ),
            ''
        ),
        value
    );

-- holdings-engine:statement f10_detail_norm
CREATE TEMP TABLE f10_detail_norm AS
WITH prepared AS (
    SELECT
        normalize_stock_code(
            COALESCE(NULLIF(query_stock_code, ''), NULLIF(SECUCODE, ''), SECURITY_CODE)
        ) AS stock_code,
        TRY_CAST(COALESCE(NULLIF(query_report_date, ''), REPORT_DATE) AS DATE) AS report_date,
        normalize_fund_code(COALESCE(NULLIF(FUND_DERIVECODE, ''), HOLDER_CODE)) AS fund_code,
        TRIM(COALESCE(HOLDER_NAME, '')) AS fund_name,
        parse_number(TOTAL_SHARES) AS shares,
        parse_number(COALESCE(NULLIF(HOLD_VALUE, ''), HOLD_MARKET_CAP)) AS market_value
    FROM f10_detail_raw
), keyed AS (
    SELECT
        prepared.*,
        COALESCE(
            NULLIF(strip_product_suffixes(simplified_product_name(fund_name)), ''),
            fund_code
        ) AS product_key
    FROM prepared
)
SELECT keyed.*
FROM keyed
JOIN requested_pairs pairs USING (stock_code, report_date)
WHERE pairs.detail_available
  AND keyed.fund_code <> '';

-- holdings-engine:statement local_detail_norm
CREATE TEMP TABLE local_detail_norm AS
WITH prepared AS (
    SELECT
        normalize_stock_code(snapshot.stock_code) AS stock_code,
        TRY_CAST(snapshot.report_date AS DATE) AS report_date,
        normalize_fund_code(snapshot.fund_code) AS fund_code,
        TRIM(COALESCE(snapshot.fund_name, '')) AS fund_name,
        COALESCE(snapshot.shares, 0.0) AS shares,
        COALESCE(snapshot.market_value, 0.0) AS market_value
    FROM source_snapshot snapshot
    JOIN requested_pairs pairs
      ON normalize_stock_code(snapshot.stock_code) = pairs.stock_code
     AND TRY_CAST(snapshot.report_date AS DATE) = pairs.report_date
    WHERE pairs.detail_available
), keyed AS (
    SELECT
        prepared.*,
        COALESCE(
            NULLIF(strip_product_suffixes(simplified_product_name(fund_name)), ''),
            fund_code
        ) AS product_key
    FROM prepared
)
SELECT *
FROM keyed
WHERE fund_code <> '';

-- holdings-engine:statement f10_code
CREATE TEMP TABLE f10_code AS
SELECT
    stock_code,
    report_date,
    fund_code AS match_key,
    MIN(product_key) AS product_key,
    SUM(shares) AS shares,
    SUM(market_value) AS market_value,
    COUNT(*) AS row_count,
    COALESCE(STRING_AGG(DISTINCT fund_code, '|' ORDER BY fund_code), '') AS fund_codes,
    COALESCE(STRING_AGG(DISTINCT NULLIF(fund_name, ''), '|' ORDER BY NULLIF(fund_name, '')), '') AS fund_names
FROM f10_detail_norm
GROUP BY stock_code, report_date, fund_code;

-- holdings-engine:statement local_code
CREATE TEMP TABLE local_code AS
SELECT
    stock_code,
    report_date,
    fund_code AS match_key,
    MIN(product_key) AS product_key,
    SUM(shares) AS shares,
    SUM(market_value) AS market_value,
    COUNT(*) AS row_count,
    COALESCE(STRING_AGG(DISTINCT fund_code, '|' ORDER BY fund_code), '') AS fund_codes,
    COALESCE(STRING_AGG(DISTINCT NULLIF(fund_name, ''), '|' ORDER BY NULLIF(fund_name, '')), '') AS fund_names
FROM local_detail_norm
GROUP BY stock_code, report_date, fund_code;

-- holdings-engine:statement f10_product
CREATE TEMP TABLE f10_product AS
SELECT
    stock_code,
    report_date,
    product_key AS match_key,
    product_key,
    SUM(shares) AS shares,
    SUM(market_value) AS market_value,
    COUNT(*) AS row_count,
    COALESCE(STRING_AGG(DISTINCT fund_code, '|' ORDER BY fund_code), '') AS fund_codes,
    COALESCE(STRING_AGG(DISTINCT NULLIF(fund_name, ''), '|' ORDER BY NULLIF(fund_name, '')), '') AS fund_names
FROM f10_detail_norm
GROUP BY stock_code, report_date, product_key;

-- holdings-engine:statement local_product
CREATE TEMP TABLE local_product AS
SELECT
    stock_code,
    report_date,
    product_key AS match_key,
    product_key,
    SUM(shares) AS shares,
    SUM(market_value) AS market_value,
    COUNT(*) AS row_count,
    COALESCE(STRING_AGG(DISTINCT fund_code, '|' ORDER BY fund_code), '') AS fund_codes,
    COALESCE(STRING_AGG(DISTINCT NULLIF(fund_name, ''), '|' ORDER BY NULLIF(fund_name, '')), '') AS fund_names
FROM local_detail_norm
GROUP BY stock_code, report_date, product_key;

-- holdings-engine:statement f10_all
CREATE TEMP VIEW f10_all AS
SELECT 'fund_code' AS level, * FROM f10_code
UNION ALL
SELECT 'fund_product' AS level, * FROM f10_product;

-- holdings-engine:statement local_all
CREATE TEMP VIEW local_all AS
SELECT 'fund_code' AS level, * FROM local_code
UNION ALL
SELECT 'fund_product' AS level, * FROM local_product;

-- holdings-engine:statement comparison_base
CREATE TEMP TABLE comparison_base AS
WITH joined AS (
    SELECT
        COALESCE(f10.level, local.level) AS level,
        COALESCE(f10.stock_code, local.stock_code) AS stock_code,
        COALESCE(f10.report_date, local.report_date) AS report_date,
        COALESCE(f10.match_key, local.match_key) AS match_key,
        COALESCE(NULLIF(f10.product_key, ''), local.product_key, '') AS product_key,
        f10.match_key IS NOT NULL AS f10_present,
        local.match_key IS NOT NULL AS local_present,
        COALESCE(f10.fund_codes, '') AS f10_fund_codes,
        COALESCE(local.fund_codes, '') AS tushare_fund_codes,
        COALESCE(f10.fund_names, '') AS f10_fund_names,
        COALESCE(local.fund_names, '') AS tushare_fund_names,
        COALESCE(f10.shares, 0.0) AS f10_shares,
        COALESCE(local.shares, 0.0) AS tushare_shares,
        COALESCE(f10.market_value, 0.0) AS f10_market_value,
        COALESCE(local.market_value, 0.0) AS tushare_market_value,
        COALESCE(f10.row_count, 0) AS f10_row_count,
        COALESCE(local.row_count, 0) AS tushare_row_count,
        options.share_abs_tol,
        options.share_rel_tol,
        options.value_abs_tol,
        options.value_rel_tol
    FROM f10_all f10
    FULL OUTER JOIN local_all local
      ON f10.level = local.level
     AND f10.stock_code = local.stock_code
     AND f10.report_date = local.report_date
     AND f10.match_key = local.match_key
    CROSS JOIN reconcile_options options
), classified AS (
    SELECT
        *,
        ABS(f10_shares - tushare_shares) <= share_abs_tol
            OR ABS(f10_shares - tushare_shares) / GREATEST(ABS(f10_shares), ABS(tushare_shares), 1.0) <= share_rel_tol
            AS share_ok,
        ABS(f10_market_value - tushare_market_value) <= value_abs_tol
            OR ABS(f10_market_value - tushare_market_value) / GREATEST(ABS(f10_market_value), ABS(tushare_market_value), 1.0) <= value_rel_tol
            AS value_ok
    FROM joined
)
SELECT
    level,
    stock_code,
    report_date,
    match_key,
    product_key,
    CASE
        WHEN f10_present AND local_present AND share_ok AND value_ok THEN 'matched_within_tolerance'
        WHEN f10_present AND local_present AND share_ok THEN 'market_value_difference'
        WHEN f10_present AND local_present AND value_ok THEN 'share_difference'
        WHEN f10_present AND local_present THEN 'share_and_value_difference'
        WHEN f10_present THEN 'missing_in_tushare'
        ELSE 'missing_in_f10'
    END AS classification,
    CASE
        WHEN f10_present AND local_present AND share_ok AND value_ok THEN 'both_sources_same_position'
        WHEN f10_present AND local_present AND share_ok THEN 'same_shares_price_or_value_differs'
        WHEN f10_present AND local_present AND value_ok THEN 'same_value_share_count_differs'
        WHEN f10_present AND local_present THEN 'both_share_and_value_differ'
        WHEN f10_present THEN 'f10_has_position_local_snapshot_missing'
        ELSE 'local_snapshot_has_position_f10_missing'
    END AS reason_hint,
    f10_fund_codes,
    tushare_fund_codes,
    f10_fund_names,
    tushare_fund_names,
    f10_shares,
    tushare_shares,
    f10_shares - tushare_shares AS share_diff,
    (f10_shares - tushare_shares) / GREATEST(ABS(f10_shares), ABS(tushare_shares), 1.0) AS share_diff_ratio,
    f10_market_value,
    tushare_market_value,
    f10_market_value - tushare_market_value AS market_value_diff,
    (f10_market_value - tushare_market_value) / GREATEST(ABS(f10_market_value), ABS(tushare_market_value), 1.0) AS market_value_diff_ratio,
    f10_row_count,
    tushare_row_count
FROM classified;

-- holdings-engine:statement comparison_rows
CREATE TEMP TABLE comparison_rows AS
SELECT
    base.level,
    base.stock_code,
    base.report_date,
    base.match_key,
    base.product_key,
    base.classification,
    CASE
        WHEN base.level = 'fund_code'
         AND base.classification IN ('missing_in_tushare', 'missing_in_f10')
         AND product.classification = 'matched_within_tolerance'
            THEN 'product_level_matched_share_class_code_diff'
        WHEN base.level = 'fund_code'
         AND base.classification IN ('missing_in_tushare', 'missing_in_f10')
         AND product.classification IN ('market_value_difference', 'share_difference', 'share_and_value_difference')
            THEN 'product_level_' || product.classification
        ELSE base.reason_hint
    END AS reason_hint,
    base.f10_fund_codes,
    base.tushare_fund_codes,
    base.f10_fund_names,
    base.tushare_fund_names,
    base.f10_shares,
    base.tushare_shares,
    base.share_diff,
    base.share_diff_ratio,
    base.f10_market_value,
    base.tushare_market_value,
    base.market_value_diff,
    base.market_value_diff_ratio,
    base.f10_row_count,
    base.tushare_row_count
FROM comparison_base base
LEFT JOIN comparison_base product
  ON product.level = 'fund_product'
 AND product.stock_code = base.stock_code
 AND product.report_date = base.report_date
 AND product.match_key = base.product_key;

-- holdings-engine:statement reconciliation_summary
CREATE TEMP TABLE reconciliation_summary AS
SELECT
    level,
    stock_code,
    report_date,
    classification,
    COUNT(*) AS row_count,
    SUM(f10_shares) AS f10_shares,
    SUM(tushare_shares) AS tushare_shares,
    SUM(f10_shares) - SUM(tushare_shares) AS share_diff,
    SUM(f10_market_value) AS f10_market_value,
    SUM(tushare_market_value) AS tushare_market_value,
    SUM(f10_market_value) - SUM(tushare_market_value) AS market_value_diff
FROM comparison_rows
GROUP BY level, stock_code, report_date, classification;

-- holdings-engine:statement f10_fund_summary
CREATE TEMP TABLE f10_fund_summary AS
WITH normalized AS (
    SELECT
        normalize_stock_code(
            COALESCE(NULLIF(query_stock_code, ''), NULLIF(SECUCODE, ''), SECURITY_CODE)
        ) AS stock_code,
        TRY_CAST(COALESCE(NULLIF(query_report_date, ''), REPORT_DATE) AS DATE) AS report_date,
        parse_number(HOULD_NUM) AS fund_holder_count,
        parse_number(TOTAL_SHARES) AS fund_shares,
        parse_number(COALESCE(NULLIF(HOLD_VALUE, ''), FREE_MARKET_CAP)) AS fund_market_value,
        filename
    FROM f10_summary_raw
    WHERE LPAD(TRIM(COALESCE(ORG_TYPE, '')), 2, '0') = '01'
       OR TRIM(COALESCE(ORG_TYPE_NAME, '')) = '基金'
)
SELECT
    normalized.stock_code,
    normalized.report_date,
    FIRST(
        fund_holder_count
        ORDER BY filename, fund_holder_count, fund_shares, fund_market_value
    ) AS fund_holder_count,
    FIRST(
        fund_shares
        ORDER BY filename, fund_holder_count, fund_shares, fund_market_value
    ) AS fund_shares,
    FIRST(
        fund_market_value
        ORDER BY filename, fund_holder_count, fund_shares, fund_market_value
    ) AS fund_market_value
FROM normalized
JOIN requested_pairs pairs USING (stock_code, report_date)
WHERE pairs.summary_available
GROUP BY normalized.stock_code, normalized.report_date;

-- holdings-engine:statement local_pair_summary
CREATE TEMP TABLE local_pair_summary AS
SELECT
    pairs.stock_code,
    pairs.report_date,
    COUNT(DISTINCT normalize_fund_code(snapshot.fund_code)) AS local_fund_holder_count,
    COALESCE(SUM(snapshot.shares), 0.0) AS local_fund_shares,
    COALESCE(SUM(snapshot.market_value), 0.0) AS local_fund_market_value
FROM requested_pairs pairs
LEFT JOIN source_snapshot snapshot
  ON normalize_stock_code(snapshot.stock_code) = pairs.stock_code
 AND TRY_CAST(snapshot.report_date AS DATE) = pairs.report_date
 AND COALESCE(snapshot.asset_type, '') = 'Stock'
GROUP BY pairs.stock_code, pairs.report_date;

-- holdings-engine:statement pair_status
CREATE TEMP TABLE pair_status AS
WITH detail_rollup AS (
    SELECT
        stock_code,
        report_date,
        COUNT(*) FILTER (WHERE level = 'fund_code') AS code_rows,
        COUNT(*) FILTER (WHERE level = 'fund_product') AS product_rows,
        COUNT(*) FILTER (WHERE classification <> 'matched_within_tolerance') AS exception_rows
    FROM comparison_rows
    GROUP BY stock_code, report_date
), joined AS (
    SELECT
        pairs.*,
        COALESCE(detail_rollup.code_rows, 0) AS code_rows,
        COALESCE(detail_rollup.product_rows, 0) AS product_rows,
        COALESCE(detail_rollup.exception_rows, 0) AS exception_rows,
        f10_fund_summary.stock_code IS NOT NULL AS f10_summary_present,
        COALESCE(f10_fund_summary.fund_holder_count, 0.0) AS f10_fund_holder_count,
        COALESCE(f10_fund_summary.fund_shares, 0.0) AS f10_fund_shares,
        COALESCE(f10_fund_summary.fund_market_value, 0.0) AS f10_fund_market_value,
        COALESCE(local_pair_summary.local_fund_holder_count, 0) AS local_fund_holder_count,
        COALESCE(local_pair_summary.local_fund_shares, 0.0) AS local_fund_shares,
        COALESCE(local_pair_summary.local_fund_market_value, 0.0) AS local_fund_market_value
    FROM requested_pairs pairs
    LEFT JOIN detail_rollup USING (stock_code, report_date)
    LEFT JOIN f10_fund_summary USING (stock_code, report_date)
    LEFT JOIN local_pair_summary USING (stock_code, report_date)
)
SELECT
    stock_code,
    report_date,
    CASE
        WHEN detail_available THEN 'reconciled'
        WHEN summary_available THEN 'summary_only_no_detail'
        ELSE 'missing_f10_detail'
    END AS reconcile_status,
    CASE
        WHEN detail_available THEN ''
        WHEN summary_available THEN 'Fund detail was not available; summary reconciliation is used.'
        ELSE ''
    END AS reconcile_error,
    CASE WHEN detail_available THEN 1 ELSE 0 END AS reconcile_attempts,
    code_rows,
    product_rows,
    exception_rows,
    CASE
        WHEN NOT f10_summary_present THEN 'missing_f10_fund_summary'
        WHEN ABS(f10_fund_shares - local_fund_shares) > 1.0
          OR ABS(f10_fund_market_value - local_fund_market_value) > 1.0
            THEN 'summary_difference'
        ELSE 'summary_reconciled'
    END AS summary_reconcile_status,
    '' AS summary_reconcile_error,
    CAST(f10_fund_holder_count AS BIGINT) AS f10_fund_holder_count,
    local_fund_holder_count,
    f10_fund_shares,
    local_fund_shares,
    f10_fund_shares - local_fund_shares AS summary_share_diff,
    f10_fund_market_value,
    local_fund_market_value,
    f10_fund_market_value - local_fund_market_value AS summary_market_value_diff,
    CASE
        WHEN local_fund_market_value = 0.0 THEN 0.0
        ELSE (f10_fund_market_value - local_fund_market_value) / local_fund_market_value
    END AS summary_market_value_diff_ratio_to_local,
    ABS(
        CASE
            WHEN local_fund_market_value = 0.0 THEN 0.0
            ELSE (f10_fund_market_value - local_fund_market_value) / local_fund_market_value
        END
    ) AS abs_summary_market_value_diff_ratio_to_local,
    CASE
        WHEN GREATEST(ABS(f10_fund_market_value), ABS(local_fund_market_value)) = 0.0 THEN 0.0
        ELSE ABS(f10_fund_market_value - local_fund_market_value)
            / GREATEST(ABS(f10_fund_market_value), ABS(local_fund_market_value))
    END AS summary_market_value_gap_ratio,
    CASE
        WHEN local_fund_shares = 0.0 THEN 0.0
        ELSE (f10_fund_shares - local_fund_shares) / local_fund_shares
    END AS summary_share_diff_ratio_to_local,
    ABS(
        CASE
            WHEN local_fund_shares = 0.0 THEN 0.0
            ELSE (f10_fund_shares - local_fund_shares) / local_fund_shares
        END
    ) AS abs_summary_share_diff_ratio_to_local,
    CASE
        WHEN GREATEST(ABS(f10_fund_shares), ABS(local_fund_shares)) = 0.0 THEN 0.0
        ELSE ABS(f10_fund_shares - local_fund_shares)
            / GREATEST(ABS(f10_fund_shares), ABS(local_fund_shares))
    END AS summary_share_gap_ratio
FROM joined;
