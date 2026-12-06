"""Selection and presentation builders (step 8i)."""

from __future__ import annotations

import duckdb

from .builder_common import SCHEMA_VERSION, _create_table
from .normalization import sql_literal


def _create_presentation(conn: duckdb.DuckDBPyConnection, *, run_id: str) -> None:
    _create_table(
        conn,
        "staging.stock_selection",
        """
        SELECT *,
            quality_grade IN ('A', 'B')
                AND x_product > 0
                AND coalesce(net_observed_capital_flow_qfq, 0) > 0
                AND holder_product_count >= 5
                AND positive_periods_latest4 >= 3 AS watch_pool_eligible,
            'quality_grade_' || CASE WHEN quality_grade IN ('A', 'B') THEN 'ok' ELSE 'not_A_or_B' END ||
            ';x_product_' || CASE WHEN x_product > 0 THEN 'ok' ELSE 'not_positive' END ||
            ';net_observed_capital_flow_qfq_' || CASE WHEN coalesce(net_observed_capital_flow_qfq, 0) > 0 THEN 'ok' ELSE 'not_positive' END ||
            ';holder_product_count_' || CASE WHEN holder_product_count >= 5 THEN 'ok' ELSE 'below_5' END ||
            ';recent_4_positive_period_count_' || CASE WHEN positive_periods_latest4 >= 3 THEN 'ok' ELSE 'below_3' END
                AS watch_reason
        FROM mart.stock_period_metrics
        """,
    )
    _create_table(
        conn,
        "staging.industry_selection",
        """
        SELECT *,
            quality_grade IN ('A', 'B')
                AND x_product > 0
                AND coalesce(net_observed_capital_flow_qfq, 0) > 0
                AND holder_product_count >= 5
                AND positive_periods_latest4 >= 3 AS watch_pool_eligible,
            'quality_grade_' || CASE WHEN quality_grade IN ('A', 'B') THEN 'ok' ELSE 'not_A_or_B' END ||
            ';x_product_' || CASE WHEN x_product > 0 THEN 'ok' ELSE 'not_positive' END ||
            ';net_observed_capital_flow_qfq_' || CASE WHEN coalesce(net_observed_capital_flow_qfq, 0) > 0 THEN 'ok' ELSE 'not_positive' END ||
            ';holder_product_count_' || CASE WHEN holder_product_count >= 5 THEN 'ok' ELSE 'below_5' END ||
            ';recent_4_positive_period_count_' || CASE WHEN positive_periods_latest4 >= 3 THEN 'ok' ELSE 'below_3' END
                AS watch_reason
        FROM mart.industry_period_metrics
        """,
    )
    _create_table(conn, "presentation.stock_quadrant", "SELECT * FROM staging.stock_selection")
    _create_table(conn, "presentation.stock_timeline", "SELECT * FROM staging.stock_selection")
    _create_table(conn, "presentation.industry_quadrant", "SELECT * FROM staging.industry_selection")
    _create_table(
        conn,
        "mart.fund_stock_reverse_lookup",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id, {sql_literal(SCHEMA_VERSION)} AS schema_version,
            t.report_period_end, t.previous_report_period_end,
            t.product_id, coalesce(t.current_product_name, t.previous_product_name) AS product_name,
            coalesce(t.current_representative_share_code, t.previous_representative_share_code) AS representative_share_code,
            coalesce(t.current_representative_share_name, t.previous_representative_share_name) AS representative_share_name,
            t.stock_code, coalesce(t.current_stock_name, t.previous_stock_name) AS stock_name,
            coalesce(t.current_industry_l2_name, t.previous_industry_l2_name, 'Unclassified') AS industry_l2_name,
            t.action AS top10_action,
            t.previous_shares, t.current_shares, t.previous_market_value, t.current_market_value,
            t.observed_shares_delta, t.observed_capital_flow_qfq,
            s.quality_grade, s.watch_pool_eligible, s.watch_reason
        FROM mart.fact_top10_transition t
        LEFT JOIN staging.stock_selection s ON s.report_period_end = t.report_period_end AND s.stock_code = t.stock_code
        """,
    )
