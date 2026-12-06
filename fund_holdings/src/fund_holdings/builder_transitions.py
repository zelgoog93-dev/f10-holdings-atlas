"""Top-10 and full-holdings transition facts (step 8i)."""

from __future__ import annotations

import duckdb
from .normalization import (
    FULL_DISCLOSURE_PERIODS,
    SCHEMA_VERSION,
    STANDARD_PERIODS,
    sql_literal,
)
from .builder_common import SCHEMA_VERSION, _create_table, _period_values

def _create_top10_transitions(
    conn: duckdb.DuckDBPyConnection,
    *,
    run_id: str,
    tolerance: float,
    standard_periods: tuple[str, ...] = STANDARD_PERIODS,
    provisional_period: str | None = None,
) -> None:
    period_values = _period_values(standard_periods)
    product_previous_gate = ""
    share_previous_gate = ""
    if provisional_period is not None:
        product_previous_gate = f"""
            WHERE p.report_period_end <> DATE {sql_literal(provisional_period)}
               OR EXISTS (
                    SELECT 1 FROM staging.fund_disclosure_coverage coverage
                    WHERE coverage.product_id = q.product_id
                      AND coverage.report_period_end = p.report_period_end
                      AND coverage.confirmed_current_disclosure
               )
        """
        share_previous_gate = f"""
            WHERE p.report_period_end <> DATE {sql_literal(provisional_period)}
               OR EXISTS (
                    SELECT 1 FROM staging.share_disclosure_coverage coverage
                    WHERE coverage.fund_share_code = q.fund_share_code
                      AND coverage.report_period_end = p.report_period_end
                      AND coverage.confirmed_current_disclosure
               )
        """
    _create_table(
        conn,
        "staging.product_top10",
        """
        WITH ranked AS (
            SELECT
                p.*,
                row_number() OVER (
                    PARTITION BY product_id, report_period_end
                    ORDER BY market_value DESC NULLS LAST, stock_code ASC
                ) AS top10_rank
            FROM core.fact_product_stock_disclosure p
        )
        SELECT * FROM ranked WHERE top10_rank <= 10
        """,
    )
    _create_table(
        conn,
        "staging.share_top10",
        "SELECT * FROM core.fact_share_stock_disclosure WHERE share_rank <= 10",
    )
    _create_table(
        conn,
        "staging.top10_period_pairs",
        f"""
        WITH periods AS (
            SELECT col0 AS report_period_end
            FROM (VALUES {period_values})
        )
        SELECT report_period_end,
               lag(report_period_end) OVER (ORDER BY report_period_end) AS previous_report_period_end
        FROM periods
        """,
    )
    _create_table(
        conn,
        "mart.fact_top10_transition",
        f"""
        WITH pairs AS (
            SELECT * FROM staging.top10_period_pairs WHERE previous_report_period_end IS NOT NULL
        ),
        keys AS (
            SELECT p.report_period_end, p.previous_report_period_end, c.product_id, c.stock_code
            FROM pairs p
            JOIN staging.product_top10 c ON c.report_period_end = p.report_period_end
            UNION
            SELECT p.report_period_end, p.previous_report_period_end, q.product_id, q.stock_code
            FROM pairs p
            JOIN staging.product_top10 q ON q.report_period_end = p.previous_report_period_end
            {product_previous_gate}
        ),
        compared AS (
            SELECT
                k.report_period_end, k.previous_report_period_end, k.product_id, k.stock_code,
                c.product_name AS current_product_name,
                q.product_name AS previous_product_name,
                c.representative_share_code AS current_representative_share_code,
                c.representative_share_name AS current_representative_share_name,
                q.representative_share_code AS previous_representative_share_code,
                q.representative_share_name AS previous_representative_share_name,
                c.stock_name AS current_stock_name, q.stock_name AS previous_stock_name,
                c.industry_l2_name AS current_industry_l2_name, q.industry_l2_name AS previous_industry_l2_name,
                c.concept_tags AS current_concept_tags, q.concept_tags AS previous_concept_tags,
                c.top10_rank AS current_top10_rank, q.top10_rank AS previous_top10_rank,
                c.shares AS current_shares, q.shares AS previous_shares,
                c.market_value AS current_market_value, q.market_value AS previous_market_value,
                c.aggregate_announcement_date AS current_announcement_date,
                q.aggregate_announcement_date AS previous_announcement_date,
                c.price_trade_date, c.raw_close, c.qfq_close, c.qfq_anchor_date,
                c.circulating_share_denominator, c.circulating_market_value,
                c.price_source, c.price_null_reason
            FROM keys k
            LEFT JOIN staging.product_top10 c
              ON c.product_id = k.product_id AND c.stock_code = k.stock_code AND c.report_period_end = k.report_period_end
            LEFT JOIN staging.product_top10 q
              ON q.product_id = k.product_id AND q.stock_code = k.stock_code AND q.report_period_end = k.previous_report_period_end
        ),
        classified AS (
            SELECT *,
                CASE
                    WHEN current_top10_rank IS NOT NULL AND previous_top10_rank IS NULL THEN 'entered_top10'
                    WHEN current_top10_rank IS NULL AND previous_top10_rank IS NOT NULL THEN 'exited_top10'
                    WHEN current_shares > previous_shares + {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'add'
                    WHEN current_shares < previous_shares - {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'reduce'
                    ELSE 'flat'
                END AS action
            FROM compared
        )
        SELECT
            {sql_literal(run_id)} AS run_id, {sql_literal(SCHEMA_VERSION)} AS schema_version,
            *,
            CASE WHEN action IN ('add', 'reduce', 'flat') THEN current_shares - previous_shares END AS observed_shares_delta,
            CASE WHEN action IN ('add', 'reduce', 'flat') THEN (current_shares - previous_shares) * qfq_close END AS observed_capital_flow_qfq
        FROM classified
        """,
    )
    _create_table(
        conn,
        "staging.share_top10_transition",
        f"""
        WITH pairs AS (
            SELECT * FROM staging.top10_period_pairs WHERE previous_report_period_end IS NOT NULL
        ),
        keys AS (
            SELECT p.report_period_end, p.previous_report_period_end, c.fund_share_code, c.stock_code
            FROM pairs p JOIN staging.share_top10 c ON c.report_period_end = p.report_period_end
            UNION
            SELECT p.report_period_end, p.previous_report_period_end, q.fund_share_code, q.stock_code
            FROM pairs p JOIN staging.share_top10 q ON q.report_period_end = p.previous_report_period_end
            {share_previous_gate}
        ),
        compared AS (
            SELECT
                k.report_period_end, k.previous_report_period_end, k.fund_share_code, k.stock_code,
                c.product_id, q.product_id AS previous_product_id,
                c.share_rank AS current_top10_rank, q.share_rank AS previous_top10_rank,
                c.shares AS current_shares, q.shares AS previous_shares,
                c.market_value AS current_market_value, q.market_value AS previous_market_value,
                c.stock_name AS current_stock_name, q.stock_name AS previous_stock_name,
                c.industry_l2_name AS current_industry_l2_name, q.industry_l2_name AS previous_industry_l2_name
            FROM keys k
            LEFT JOIN staging.share_top10 c
              ON c.fund_share_code = k.fund_share_code AND c.stock_code = k.stock_code AND c.report_period_end = k.report_period_end
            LEFT JOIN staging.share_top10 q
              ON q.fund_share_code = k.fund_share_code AND q.stock_code = k.stock_code AND q.report_period_end = k.previous_report_period_end
        )
        SELECT *,
            CASE
                WHEN current_top10_rank IS NOT NULL AND previous_top10_rank IS NULL THEN 'entered_top10'
                WHEN current_top10_rank IS NULL AND previous_top10_rank IS NOT NULL THEN 'exited_top10'
                WHEN current_shares > previous_shares + {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'add'
                WHEN current_shares < previous_shares - {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'reduce'
                ELSE 'flat'
            END AS action
        FROM compared
        """,
    )



def _create_full_and_industry_transitions(
    conn: duckdb.DuckDBPyConnection,
    *,
    run_id: str,
    tolerance: float,
    full_disclosure_periods: tuple[str, ...] = FULL_DISCLOSURE_PERIODS,
    provisional_period: str | None = None,
) -> None:
    full_values = _period_values(full_disclosure_periods)
    product_previous_gate = ""
    share_previous_gate = ""
    if provisional_period is not None:
        product_previous_gate = f"""
            WHERE p.report_period_end <> DATE {sql_literal(provisional_period)}
               OR EXISTS (
                    SELECT 1 FROM staging.fund_disclosure_coverage coverage
                    WHERE coverage.product_id = q.product_id
                      AND coverage.report_period_end = p.report_period_end
                      AND coverage.confirmed_current_disclosure
               )
        """
        share_previous_gate = f"""
            WHERE p.report_period_end <> DATE {sql_literal(provisional_period)}
               OR EXISTS (
                    SELECT 1 FROM staging.share_disclosure_coverage coverage
                    WHERE coverage.fund_share_code = q.fund_share_code
                      AND coverage.report_period_end = p.report_period_end
                      AND coverage.confirmed_current_disclosure
               )
        """
    _create_table(
        conn,
        "mart.fact_full_transition",
        f"""
        WITH periods AS (
            SELECT col0 AS report_period_end FROM (VALUES {full_values})
        ), pairs AS (
            SELECT report_period_end, lag(report_period_end) OVER (ORDER BY report_period_end) AS previous_report_period_end
            FROM periods
        ), keys AS (
            SELECT p.report_period_end, p.previous_report_period_end, c.product_id, c.stock_code
            FROM pairs p JOIN core.fact_product_stock_disclosure c ON c.report_period_end = p.report_period_end
            WHERE p.previous_report_period_end IS NOT NULL
            UNION
            SELECT p.report_period_end, p.previous_report_period_end, q.product_id, q.stock_code
            FROM pairs p JOIN core.fact_product_stock_disclosure q ON q.report_period_end = p.previous_report_period_end
            WHERE p.previous_report_period_end IS NOT NULL
        ), compared AS (
            SELECT
                k.report_period_end, k.previous_report_period_end, k.product_id, k.stock_code,
                coalesce(c.product_name, q.product_name) AS product_name,
                coalesce(c.representative_share_code, q.representative_share_code) AS representative_share_code,
                coalesce(c.representative_share_name, q.representative_share_name) AS representative_share_name,
                coalesce(c.stock_name, q.stock_name) AS stock_name,
                coalesce(c.industry_l2_name, q.industry_l2_name) AS industry_l2_name,
                c.shares AS current_shares, q.shares AS previous_shares,
                c.market_value AS current_market_value, q.market_value AS previous_market_value
            FROM keys k
            LEFT JOIN core.fact_product_stock_disclosure c ON c.product_id = k.product_id AND c.stock_code = k.stock_code AND c.report_period_end = k.report_period_end
            LEFT JOIN core.fact_product_stock_disclosure q ON q.product_id = k.product_id AND q.stock_code = k.stock_code AND q.report_period_end = k.previous_report_period_end
        )
        SELECT
            {sql_literal(run_id)} AS run_id, {sql_literal(SCHEMA_VERSION)} AS schema_version,
            *,
            CASE
                WHEN current_shares IS NOT NULL AND previous_shares IS NULL THEN 'new'
                WHEN current_shares IS NULL AND previous_shares IS NOT NULL THEN 'exit'
                WHEN current_shares > previous_shares + {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'add'
                WHEN current_shares < previous_shares - {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'reduce'
                ELSE 'flat'
            END AS action
        FROM compared
        """,
    )
    _create_table(
        conn,
        "staging.product_top10_industry",
        """
        SELECT
            product_id, report_period_end,
            coalesce(nullif(trim(industry_l2_name), ''), 'Unclassified') AS industry_l2_name,
            sum(shares) AS industry_shares,
            sum(market_value) AS industry_market_value
        FROM staging.product_top10
        GROUP BY 1, 2, 3
        """,
    )
    _create_table(
        conn,
        "staging.share_top10_industry",
        """
        SELECT
            fund_share_code, report_period_end,
            coalesce(nullif(trim(industry_l2_name), ''), 'Unclassified') AS industry_l2_name,
            sum(shares) AS industry_shares,
            sum(market_value) AS industry_market_value
        FROM staging.share_top10
        GROUP BY 1, 2, 3
        """,
    )
    _create_table(
        conn,
        "mart.fact_product_industry_transition",
        f"""
        WITH pairs AS (SELECT * FROM staging.top10_period_pairs WHERE previous_report_period_end IS NOT NULL),
        keys AS (
            SELECT p.report_period_end, p.previous_report_period_end, c.product_id, c.industry_l2_name
            FROM pairs p JOIN staging.product_top10_industry c ON c.report_period_end = p.report_period_end
            UNION
            SELECT p.report_period_end, p.previous_report_period_end, q.product_id, q.industry_l2_name
            FROM pairs p JOIN staging.product_top10_industry q ON q.report_period_end = p.previous_report_period_end
            {product_previous_gate}
        ), compared AS (
            SELECT
                k.report_period_end, k.previous_report_period_end, k.product_id, k.industry_l2_name,
                c.industry_shares AS current_shares, q.industry_shares AS previous_shares,
                c.industry_market_value AS current_market_value, q.industry_market_value AS previous_market_value
            FROM keys k
            LEFT JOIN staging.product_top10_industry c ON c.product_id = k.product_id AND c.industry_l2_name = k.industry_l2_name AND c.report_period_end = k.report_period_end
            LEFT JOIN staging.product_top10_industry q ON q.product_id = k.product_id AND q.industry_l2_name = k.industry_l2_name AND q.report_period_end = k.previous_report_period_end
        )
        SELECT
            {sql_literal(run_id)} AS run_id, {sql_literal(SCHEMA_VERSION)} AS schema_version,
            *,
            CASE
                WHEN current_shares IS NOT NULL AND previous_shares IS NULL THEN 'entered_top10'
                WHEN current_shares IS NULL AND previous_shares IS NOT NULL THEN 'exited_top10'
                WHEN current_shares > previous_shares + {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'add'
                WHEN current_shares < previous_shares - {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'reduce'
                ELSE 'flat'
            END AS action
        FROM compared
        """,
    )
    _create_table(
        conn,
        "staging.share_industry_transition",
        f"""
        WITH pairs AS (SELECT * FROM staging.top10_period_pairs WHERE previous_report_period_end IS NOT NULL),
        keys AS (
            SELECT p.report_period_end, p.previous_report_period_end, c.fund_share_code, c.industry_l2_name
            FROM pairs p JOIN staging.share_top10_industry c ON c.report_period_end = p.report_period_end
            UNION
            SELECT p.report_period_end, p.previous_report_period_end, q.fund_share_code, q.industry_l2_name
            FROM pairs p JOIN staging.share_top10_industry q ON q.report_period_end = p.previous_report_period_end
            {share_previous_gate}
        ), compared AS (
            SELECT
                k.report_period_end, k.previous_report_period_end, k.fund_share_code, k.industry_l2_name,
                c.industry_shares AS current_shares, q.industry_shares AS previous_shares
            FROM keys k
            LEFT JOIN staging.share_top10_industry c ON c.fund_share_code = k.fund_share_code AND c.industry_l2_name = k.industry_l2_name AND c.report_period_end = k.report_period_end
            LEFT JOIN staging.share_top10_industry q ON q.fund_share_code = k.fund_share_code AND q.industry_l2_name = k.industry_l2_name AND q.report_period_end = k.previous_report_period_end
        )
        SELECT *,
            CASE
                WHEN current_shares IS NOT NULL AND previous_shares IS NULL THEN 'entered_top10'
                WHEN current_shares IS NULL AND previous_shares IS NOT NULL THEN 'exited_top10'
                WHEN current_shares > previous_shares + {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'add'
                WHEN current_shares < previous_shares - {tolerance} * greatest(1.0, abs(current_shares), abs(previous_shares)) THEN 'reduce'
                ELSE 'flat'
            END AS action
        FROM compared
        """,
    )
