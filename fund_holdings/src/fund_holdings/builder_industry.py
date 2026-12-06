"""Industry-level staging and mart builders (step 8i)."""

from __future__ import annotations

import duckdb

from .builder_common import SCHEMA_VERSION, _create_table
from .normalization import sql_literal


def _create_industry_marts(conn: duckdb.DuckDBPyConnection, *, run_id: str) -> None:
    _create_table(
        conn,
        "staging.industry_product_metrics",
        """
        SELECT
            report_period_end, industry_l2_name,
            count(DISTINCT CASE WHEN current_shares IS NOT NULL THEN product_id END) AS holder_product_count,
            count(DISTINCT CASE WHEN action = 'add' THEN product_id END) AS add_product_count,
            count(DISTINCT CASE WHEN action = 'reduce' THEN product_id END) AS reduce_product_count,
            count(DISTINCT CASE WHEN action = 'entered_top10' THEN product_id END) AS entered_top10_product_count,
            count(DISTINCT CASE WHEN action = 'exited_top10' THEN product_id END) AS exited_top10_product_count,
            sum(coalesce(current_market_value, 0.0)) AS top10_disclosed_market_value
        FROM mart.fact_product_industry_transition
        GROUP BY 1, 2
        """,
    )
    _create_table(
        conn,
        "staging.industry_flow_metrics",
        """
        SELECT
            report_period_end,
            coalesce(current_industry_l2_name, previous_industry_l2_name, 'Unclassified') AS industry_l2_name,
            count(DISTINCT CASE WHEN action IN ('add', 'reduce', 'flat') THEN product_id END)
                AS continuous_top10_product_count,
            count(DISTINCT CASE WHEN observed_capital_flow_qfq IS NOT NULL THEN product_id END)
                AS observable_flow_product_count,
            sum(observed_capital_flow_qfq) AS net_observed_capital_flow_qfq,
            sum(abs(observed_capital_flow_qfq)) AS gross_observed_capital_flow_qfq
        FROM mart.fact_top10_transition
        GROUP BY 1, 2
        """,
    )
    _create_table(
        conn,
        "staging.industry_share_metrics",
        """
        SELECT
            report_period_end, industry_l2_name,
            count(DISTINCT CASE WHEN current_shares IS NOT NULL THEN fund_share_code END) AS holder_share_count,
            count(DISTINCT CASE WHEN action = 'add' THEN fund_share_code END) AS add_share_count,
            count(DISTINCT CASE WHEN action = 'reduce' THEN fund_share_code END) AS reduce_share_count,
            count(DISTINCT CASE WHEN action = 'entered_top10' THEN fund_share_code END) AS entered_top10_share_count,
            count(DISTINCT CASE WHEN action = 'exited_top10' THEN fund_share_code END) AS exited_top10_share_count
        FROM staging.share_industry_transition
        GROUP BY 1, 2
        """,
    )
    _create_table(
        conn,
        "staging.industry_stock_evidence",
        """
        SELECT
            report_period_end,
            industry_l2_name,
            max(holding_quality_grade) AS holding_quality_grade,
            max(valuation_quality_grade) AS valuation_quality_grade,
            max(analysis_ready_grade) AS analysis_ready_grade,
            CASE
                WHEN count(*) FILTER (WHERE verification_status = 'not_run') > 0 THEN 'contains_not_run'
                WHEN count(*) FILTER (WHERE verification_status = 'scope_not_comparable') = count(*)
                    THEN 'scope_not_comparable'
                ELSE 'mixed_verification_scope'
            END AS verification_status,
            max(latest_announcement_date) AS latest_announcement_date,
            sum(circulating_market_value) AS circulating_market_value
        FROM mart.stock_period_metrics
        GROUP BY 1, 2
        """,
    )
    _create_table(
        conn,
        "staging.industry_stock_return_metrics",
        """
        WITH constituent_weights AS (
            SELECT
                report_period_end,
                coalesce(current_industry_l2_name, previous_industry_l2_name, 'Unclassified') AS industry_l2_name,
                stock_code,
                sum(previous_market_value) AS prior_disclosed_market_value
            FROM mart.fact_top10_transition
            WHERE current_top10_rank IS NOT NULL
            GROUP BY 1, 2, 3
        )
        SELECT
            w.report_period_end,
            w.industry_l2_name,
            median(pp.qoq_return) FILTER (WHERE pp.qoq_return IS NOT NULL)
                AS constituent_median_report_period_return,
            median(pp.qoq_return) FILTER (WHERE pp.qoq_return IS NOT NULL)
                AS constituent_median_report_period_return_pct,
            sum(CASE
                WHEN pp.qoq_return IS NOT NULL AND w.prior_disclosed_market_value IS NOT NULL
                    THEN pp.qoq_return * w.prior_disclosed_market_value
            END) / NULLIF(sum(CASE
                WHEN pp.qoq_return IS NOT NULL AND w.prior_disclosed_market_value IS NOT NULL
                    THEN w.prior_disclosed_market_value
            END), 0) AS prior_disclosed_market_value_weighted_return,
            sum(CASE
                WHEN pp.qoq_return IS NOT NULL AND w.prior_disclosed_market_value IS NOT NULL
                    THEN pp.qoq_return * w.prior_disclosed_market_value
            END) / NULLIF(sum(CASE
                WHEN pp.qoq_return IS NOT NULL AND w.prior_disclosed_market_value IS NOT NULL
                    THEN w.prior_disclosed_market_value
            END), 0) AS disclosed_value_weighted_report_period_return_pct
        FROM constituent_weights w
        LEFT JOIN core.fact_stock_period_price pp USING (report_period_end, stock_code)
        GROUP BY 1, 2
        """,
    )
    _create_table(
        conn,
        "staging.industry_period_base_metrics",
        """
        SELECT
            p.report_period_end,
            p.industry_l2_name,
            coalesce(e.holding_quality_grade, 'E') AS holding_quality_grade,
            coalesce(e.valuation_quality_grade, 'E') AS valuation_quality_grade,
            coalesce(e.analysis_ready_grade, 'E') AS analysis_ready_grade,
            coalesce(e.verification_status, 'not_run') AS verification_status,
            p.holder_product_count,
            p.add_product_count,
            p.reduce_product_count,
            p.entered_top10_product_count,
            p.exited_top10_product_count,
            coalesce(g.continuous_top10_product_count, 0) AS continuous_top10_product_count,
            coalesce(g.observable_flow_product_count, 0) AS observable_flow_product_count,
            g.net_observed_capital_flow_qfq,
            g.gross_observed_capital_flow_qfq,
            coalesce(s.holder_share_count, 0) AS holder_share_count,
            coalesce(s.add_share_count, 0) AS add_share_count,
            coalesce(s.reduce_share_count, 0) AS reduce_share_count,
            coalesce(s.entered_top10_share_count, 0) AS entered_top10_share_count,
            coalesce(s.exited_top10_share_count, 0) AS exited_top10_share_count,
            e.latest_announcement_date,
            e.circulating_market_value,
            p.top10_disclosed_market_value,
            p.top10_disclosed_market_value / NULLIF(e.circulating_market_value, 0)
                AS top10_disclosed_mv_pct_circ_mv,
            r.constituent_median_report_period_return,
            r.constituent_median_report_period_return_pct,
            r.prior_disclosed_market_value_weighted_return,
            r.disclosed_value_weighted_report_period_return_pct
        FROM staging.industry_product_metrics p
        LEFT JOIN staging.industry_flow_metrics g USING (report_period_end, industry_l2_name)
        LEFT JOIN staging.industry_share_metrics s USING (report_period_end, industry_l2_name)
        LEFT JOIN staging.industry_stock_evidence e USING (report_period_end, industry_l2_name)
        LEFT JOIN staging.industry_stock_return_metrics r USING (report_period_end, industry_l2_name)
        """,
    )
    _create_table(
        conn,
        "staging.industry_period_continuity",
        """
        WITH strengths AS (
            SELECT
                report_period_end,
                industry_l2_name,
                add_product_count - reduce_product_count AS net_breadth_product,
                add_product_count + reduce_product_count AS gross_action_product,
                net_observed_capital_flow_qfq,
                gross_observed_capital_flow_qfq,
                entered_top10_product_count,
                exited_top10_product_count,
                continuous_top10_product_count,
                observable_flow_product_count,
                CASE WHEN add_product_count + reduce_product_count = 0 THEN NULL
                     ELSE 1.0 * (add_product_count - reduce_product_count)
                          / (add_product_count + reduce_product_count) END AS breadth_strength,
                CASE WHEN gross_observed_capital_flow_qfq IS NULL OR gross_observed_capital_flow_qfq = 0 THEN NULL
                     ELSE net_observed_capital_flow_qfq / gross_observed_capital_flow_qfq END AS amount_strength,
                CASE WHEN entered_top10_product_count + exited_top10_product_count = 0 THEN NULL
                     ELSE 1.0 * (entered_top10_product_count - exited_top10_product_count)
                          / (entered_top10_product_count + exited_top10_product_count) END AS migration_strength,
                CASE WHEN continuous_top10_product_count = 0 THEN NULL
                     ELSE 1.0 * observable_flow_product_count / continuous_top10_product_count END
                    AS observable_flow_coverage,
                add_product_count - reduce_product_count > 0
                    AND coalesce(net_observed_capital_flow_qfq, 0) > 0 AS is_positive_period
            FROM staging.industry_period_base_metrics
        ), compared AS (
            SELECT
                c.*,
                previous.report_period_end AS previous_metric_period_end,
                previous.net_breadth_product AS previous_net_breadth_product,
                previous.gross_action_product AS previous_gross_action_product,
                previous.net_observed_capital_flow_qfq AS previous_net_observed_capital_flow_qfq,
                previous.gross_observed_capital_flow_qfq AS previous_gross_observed_capital_flow_qfq,
                previous.amount_strength AS previous_amount_strength,
                previous.breadth_strength AS previous_breadth_strength,
                previous.migration_strength AS previous_migration_strength,
                previous.observable_flow_coverage AS previous_observable_flow_coverage,
                previous.is_positive_period AS previous_is_positive_period,
                year_ago.net_breadth_product AS year_ago_net_breadth_product,
                year_ago.gross_action_product AS year_ago_gross_action_product,
                year_ago.net_observed_capital_flow_qfq AS year_ago_net_observed_capital_flow_qfq,
                year_ago.gross_observed_capital_flow_qfq AS year_ago_gross_observed_capital_flow_qfq,
                year_ago.amount_strength AS year_ago_amount_strength,
                year_ago.breadth_strength AS year_ago_breadth_strength,
                year_ago.migration_strength AS year_ago_migration_strength,
                year_ago.observable_flow_coverage AS year_ago_observable_flow_coverage
            FROM strengths c
            JOIN staging.top10_period_pairs pairs USING (report_period_end)
            LEFT JOIN strengths previous
              ON previous.industry_l2_name = c.industry_l2_name
             AND previous.report_period_end = pairs.previous_report_period_end
            LEFT JOIN strengths year_ago
              ON year_ago.industry_l2_name = c.industry_l2_name
             AND year_ago.report_period_end = c.report_period_end - INTERVAL 1 YEAR
        ), streak_groups AS (
            SELECT *,
                sum(CASE
                    WHEN is_positive_period
                     AND coalesce(previous_is_positive_period, FALSE)
                     AND previous_metric_period_end IS NOT NULL THEN 0
                    ELSE 1
                END) OVER (
                    PARTITION BY industry_l2_name ORDER BY report_period_end
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ) AS positive_streak_group
            FROM compared
        )
        SELECT
            report_period_end,
            industry_l2_name,
            net_breadth_product,
            gross_action_product,
            breadth_strength,
            net_observed_capital_flow_qfq,
            gross_observed_capital_flow_qfq,
            amount_strength,
            migration_strength,
            observable_flow_coverage,
            CASE WHEN previous_metric_period_end IS NULL THEN NULL
                 ELSE net_breadth_product - previous_net_breadth_product END AS net_breadth_product_qoq_delta,
            CASE WHEN previous_metric_period_end IS NULL THEN NULL
                 ELSE breadth_strength - previous_breadth_strength END AS breadth_strength_qoq_delta,
            CASE WHEN previous_metric_period_end IS NULL THEN NULL
                 ELSE gross_action_product - previous_gross_action_product END AS gross_action_product_qoq_delta,
            CASE WHEN previous_metric_period_end IS NULL THEN NULL
                 ELSE net_observed_capital_flow_qfq - previous_net_observed_capital_flow_qfq END
                AS net_observed_capital_flow_qfq_qoq_delta,
            CASE WHEN previous_metric_period_end IS NULL THEN NULL
                 ELSE gross_observed_capital_flow_qfq - previous_gross_observed_capital_flow_qfq END
                AS gross_observed_capital_flow_qfq_qoq_delta,
            CASE WHEN previous_metric_period_end IS NULL THEN NULL
                 ELSE amount_strength - previous_amount_strength END AS amount_strength_qoq_delta,
            CASE WHEN previous_metric_period_end IS NULL THEN NULL
                 ELSE migration_strength - previous_migration_strength END AS migration_strength_qoq_delta,
            CASE WHEN previous_metric_period_end IS NULL THEN NULL
                 ELSE observable_flow_coverage - previous_observable_flow_coverage END
                AS observable_flow_coverage_qoq_delta,
            CASE WHEN year_ago_net_breadth_product IS NULL THEN NULL
                 ELSE net_breadth_product - year_ago_net_breadth_product END AS net_breadth_product_yoy_delta,
            CASE WHEN year_ago_breadth_strength IS NULL THEN NULL
                 ELSE breadth_strength - year_ago_breadth_strength END AS breadth_strength_yoy_delta,
            CASE WHEN year_ago_gross_action_product IS NULL THEN NULL
                 ELSE gross_action_product - year_ago_gross_action_product END AS gross_action_product_yoy_delta,
            CASE WHEN year_ago_net_observed_capital_flow_qfq IS NULL THEN NULL
                 ELSE net_observed_capital_flow_qfq - year_ago_net_observed_capital_flow_qfq END
                AS net_observed_capital_flow_qfq_yoy_delta,
            CASE WHEN year_ago_gross_observed_capital_flow_qfq IS NULL THEN NULL
                 ELSE gross_observed_capital_flow_qfq - year_ago_gross_observed_capital_flow_qfq END
                AS gross_observed_capital_flow_qfq_yoy_delta,
            CASE WHEN year_ago_amount_strength IS NULL THEN NULL
                 ELSE amount_strength - year_ago_amount_strength END AS amount_strength_yoy_delta,
            CASE WHEN year_ago_migration_strength IS NULL THEN NULL
                 ELSE migration_strength - year_ago_migration_strength END AS migration_strength_yoy_delta,
            CASE WHEN year_ago_observable_flow_coverage IS NULL THEN NULL
                 ELSE observable_flow_coverage - year_ago_observable_flow_coverage END
                AS observable_flow_coverage_yoy_delta,
            CASE WHEN is_positive_period THEN count(*) FILTER (WHERE is_positive_period) OVER (
                PARTITION BY industry_l2_name, positive_streak_group
                ORDER BY report_period_end ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            ) ELSE 0 END AS positive_streak_quarters,
            (
                SELECT count(*)
                FROM strengths latest
                WHERE latest.industry_l2_name = streak_groups.industry_l2_name
                  AND latest.report_period_end BETWEEN streak_groups.report_period_end - INTERVAL 9 MONTH
                      AND streak_groups.report_period_end
                  AND latest.is_positive_period
            ) AS positive_periods_latest4
        FROM streak_groups
        """,
    )
    _create_table(
        conn,
        "mart.industry_period_metrics",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            b.*,
            c.* EXCLUDE (report_period_end, industry_l2_name, net_observed_capital_flow_qfq),
            c.positive_periods_latest4 AS recent_4_positive_period_count,
            CASE WHEN pairs.previous_report_period_end IS NULL OR previous.holder_product_count IS NULL THEN NULL
                 ELSE b.holder_product_count - previous.holder_product_count END AS holder_product_count_qoq_delta,
            CASE WHEN year_ago.holder_product_count IS NULL THEN NULL
                 ELSE b.holder_product_count - year_ago.holder_product_count END AS holder_product_count_yoy_delta,
            b.analysis_ready_grade AS quality_grade,
            b.add_product_count - b.reduce_product_count AS x_product,
            b.entered_top10_product_count - b.exited_top10_product_count AS y_product,
            b.add_share_count - b.reduce_share_count AS x_share,
            b.entered_top10_share_count - b.exited_top10_share_count AS y_share
        FROM staging.industry_period_base_metrics b
        JOIN staging.industry_period_continuity c USING (report_period_end, industry_l2_name)
        LEFT JOIN staging.top10_period_pairs pairs USING (report_period_end)
        LEFT JOIN staging.industry_period_base_metrics previous
          ON previous.industry_l2_name = b.industry_l2_name
         AND previous.report_period_end = pairs.previous_report_period_end
        LEFT JOIN staging.industry_period_base_metrics year_ago
          ON year_ago.industry_l2_name = b.industry_l2_name
         AND year_ago.report_period_end = b.report_period_end - INTERVAL 1 YEAR
        """,
    )
