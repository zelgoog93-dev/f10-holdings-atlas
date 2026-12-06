"""Stock-level staging/mart builders and the transitions orchestrator (step 8i)."""

from __future__ import annotations

import duckdb

from .builder_common import SCHEMA_VERSION, _create_table
from .builder_industry import _create_industry_marts
from .builder_presentation import _create_presentation
from .normalization import sql_literal


def _create_stock_marts(conn: duckdb.DuckDBPyConnection, *, run_id: str) -> None:
    _create_table(
        conn,
        "staging.stock_product_metrics",
        """
        SELECT
            report_period_end, stock_code,
            min(coalesce(current_stock_name, previous_stock_name)) AS stock_name,
            min(coalesce(current_industry_l2_name, previous_industry_l2_name, 'Unclassified')) AS industry_l2_name,
            min(coalesce(current_concept_tags, previous_concept_tags)) AS concept_tags,
            count(DISTINCT CASE WHEN current_top10_rank IS NOT NULL THEN product_id END) AS holder_product_count,
            count(DISTINCT CASE WHEN action = 'add' THEN product_id END) AS add_product_count,
            count(DISTINCT CASE WHEN action = 'reduce' THEN product_id END) AS reduce_product_count,
            count(DISTINCT CASE WHEN action = 'entered_top10' THEN product_id END) AS entered_top10_product_count,
            count(DISTINCT CASE WHEN action = 'exited_top10' THEN product_id END) AS exited_top10_product_count,
            count(DISTINCT CASE WHEN action IN ('add', 'reduce', 'flat') THEN product_id END)
                AS continuous_top10_product_count,
            count(DISTINCT CASE WHEN observed_capital_flow_qfq IS NOT NULL THEN product_id END)
                AS observable_flow_product_count,
            sum(CASE WHEN action = 'add' THEN observed_shares_delta END)
                AS added_observed_shares,
            sum(CASE WHEN action = 'reduce' THEN -observed_shares_delta END)
                AS reduced_observed_shares,
            sum(CASE WHEN action = 'entered_top10' THEN current_shares END)
                AS entered_top10_current_shares,
            sum(CASE WHEN action = 'exited_top10' THEN previous_shares END)
                AS exited_top10_previous_shares,
            sum(observed_shares_delta) AS net_observed_shares_delta,
            sum(abs(observed_shares_delta)) AS gross_observed_shares_delta,
            sum(observed_capital_flow_qfq) AS net_observed_capital_flow_qfq,
            sum(abs(observed_capital_flow_qfq)) AS gross_observed_capital_flow_qfq,
            max(coalesce(current_announcement_date, previous_announcement_date)) AS latest_announcement_date,
            arg_max(price_trade_date, coalesce(current_announcement_date, previous_announcement_date)) AS price_trade_date,
            arg_max(raw_close, coalesce(current_announcement_date, previous_announcement_date)) AS raw_close,
            arg_max(qfq_close, coalesce(current_announcement_date, previous_announcement_date)) AS qfq_close,
            arg_max(qfq_anchor_date, coalesce(current_announcement_date, previous_announcement_date)) AS qfq_anchor_date,
            arg_max(circulating_share_denominator, coalesce(current_announcement_date, previous_announcement_date))
                AS circulating_share_denominator,
            arg_max(circulating_market_value, coalesce(current_announcement_date, previous_announcement_date)) AS circulating_market_value,
            arg_max(price_source, coalesce(current_announcement_date, previous_announcement_date)) AS price_source,
            arg_max(price_null_reason, coalesce(current_announcement_date, previous_announcement_date)) AS source_price_null_reason,
            sum(current_shares) AS top10_disclosed_shares,
            sum(coalesce(current_market_value, 0.0)) AS top10_disclosed_market_value
        FROM mart.fact_top10_transition
        GROUP BY 1, 2
        """,
    )
    _create_table(
        conn,
        "staging.stock_holding_evidence",
        """
        SELECT
            report_period_end,
            stock_code,
            count(*) AS product_disclosure_count,
            count(*) FILTER (
                WHERE product_id IS NULL
                   OR nullif(trim(product_name), '') IS NULL
                   OR representative_share_code IS NULL
                   OR shares IS NULL
                   OR market_value IS NULL
            ) AS incomplete_product_disclosure_count,
            count(*) FILTER (WHERE share_class_conflict) AS share_class_conflict_count,
            sum(CASE WHEN share_class_conflict THEN coalesce(market_value, 0.0) ELSE 0.0 END)
                / NULLIF(sum(coalesce(market_value, 0.0)), 0.0) AS share_class_conflict_market_value_ratio,
            count(*) FILTER (WHERE provider IS NULL OR source_rank IS NULL) AS source_warning_count
        FROM core.fact_product_stock_disclosure
        GROUP BY 1, 2
        """,
    )
    _create_table(
        conn,
        "staging.stock_transition_evidence",
        """
        SELECT
            report_period_end,
            stock_code,
            count(*) AS transition_row_count,
            count(*) FILTER (
                WHERE action IN ('entered_top10', 'exited_top10', 'add', 'reduce', 'flat')
                  AND product_id IS NOT NULL
                  AND coalesce(current_product_name, previous_product_name) IS NOT NULL
                  AND coalesce(current_representative_share_code, previous_representative_share_code) IS NOT NULL
            ) AS valid_transition_key_count,
            count(*) FILTER (
                WHERE action NOT IN ('entered_top10', 'exited_top10', 'add', 'reduce', 'flat')
                   OR product_id IS NULL
            ) AS structurally_invalid_transition_count,
            count(*) FILTER (
                WHERE coalesce(current_product_name, previous_product_name) IS NULL
                   OR coalesce(current_representative_share_code, previous_representative_share_code) IS NULL
            ) AS unresolved_product_mapping_count
        FROM mart.fact_top10_transition
        GROUP BY 1, 2
        """,
    )
    _create_table(
        conn,
        "staging.stock_share_metrics",
        """
        SELECT
            report_period_end, stock_code,
            count(DISTINCT CASE WHEN current_top10_rank IS NOT NULL THEN fund_share_code END) AS holder_share_count,
            count(DISTINCT CASE WHEN action = 'add' THEN fund_share_code END) AS add_share_count,
            count(DISTINCT CASE WHEN action = 'reduce' THEN fund_share_code END) AS reduce_share_count,
            count(DISTINCT CASE WHEN action = 'entered_top10' THEN fund_share_code END) AS entered_top10_share_count,
            count(DISTINCT CASE WHEN action = 'exited_top10' THEN fund_share_code END) AS exited_top10_share_count
        FROM staging.share_top10_transition
        GROUP BY 1, 2
        """,
    )
    _create_table(
        conn,
        "staging.stock_period_base_metrics",
        """
        WITH quality_inputs AS (
            SELECT
                p.report_period_end, p.stock_code, p.stock_name, p.industry_l2_name, p.concept_tags,
                p.holder_product_count, p.add_product_count, p.reduce_product_count,
                p.entered_top10_product_count, p.exited_top10_product_count,
                p.continuous_top10_product_count, p.observable_flow_product_count,
                p.added_observed_shares, p.reduced_observed_shares,
                p.entered_top10_current_shares, p.exited_top10_previous_shares,
                p.net_observed_shares_delta, p.gross_observed_shares_delta,
                p.net_observed_capital_flow_qfq, p.gross_observed_capital_flow_qfq,
                coalesce(s.holder_share_count, 0) AS holder_share_count,
                coalesce(s.add_share_count, 0) AS add_share_count,
                coalesce(s.reduce_share_count, 0) AS reduce_share_count,
                coalesce(s.entered_top10_share_count, 0) AS entered_top10_share_count,
                coalesce(s.exited_top10_share_count, 0) AS exited_top10_share_count,
                p.latest_announcement_date, p.price_trade_date, p.raw_close, p.qfq_close, p.qfq_anchor_date,
                p.circulating_share_denominator, p.circulating_market_value,
                p.top10_disclosed_shares, p.top10_disclosed_market_value,
                p.price_source,
                CASE
                    WHEN p.holder_product_count = 0 THEN 'exit_only_no_current_disclosure_price'
                    ELSE p.source_price_null_reason
                END AS price_null_reason,
                pp.actual_trade_date AS period_actual_trade_date,
                pp.actual_trade_date AS report_period_price_trade_date,
                pp.period_end_trade_date AS period_end_trade_date,
                pp.raw_close AS period_raw_close,
                pp.raw_close AS report_period_raw_close,
                pp.qfq_close AS period_qfq_close,
                pp.qfq_close AS report_period_qfq_close,
                pp.adj_factor AS period_adj_factor,
                pp.qfq_anchor AS period_qfq_anchor,
                pp.qfq_anchor AS report_period_qfq_anchor_date,
                pp.source AS period_price_source,
                pp.source AS report_period_price_source,
                pp.source_market_file AS period_source_market_file,
                pp.pre_close_source_trade_date AS period_pre_close_source_trade_date,
                pp.adjustment_factor_source AS period_adjustment_factor_source,
                pp.qfq_null_reason AS period_qfq_null_reason,
                pp.implied_price_observation_count AS period_implied_price_observation_count,
                pp.implied_price_relative_mad AS period_implied_price_relative_mad,
                pp.implied_price_p95_relative_deviation AS period_implied_price_p95_relative_deviation,
                pp.price_observation_type,
                pp.price_is_derived,
                pp.derivation_reason AS period_price_derivation_reason,
                pp.null_reason AS period_price_null_reason,
                pp.null_reason AS report_period_price_null_reason,
                pp.qoq_return,
                pp.qoq_return AS report_period_return_pct,
                pp.qoq_return_null_reason,
                pp.yoy_return,
                pp.yoy_return AS report_period_yoy_return_pct,
                pp.yoy_return_null_reason,
                pp.announcement_to_announcement_return,
                pp.announcement_to_announcement_return AS announcement_interval_return_pct,
                pp.announcement_to_announcement_return_null_reason,
                h.incomplete_product_disclosure_count,
                h.share_class_conflict_count,
                h.source_warning_count,
                t.valid_transition_key_count,
                t.structurally_invalid_transition_count,
                t.unresolved_product_mapping_count,
                CASE
                    WHEN coalesce(t.valid_transition_key_count, 0) = 0 THEN 'D'
                    WHEN coalesce(t.unresolved_product_mapping_count, 0) = 0
                      AND coalesce(h.incomplete_product_disclosure_count, 1) = 0
                      AND coalesce(h.share_class_conflict_market_value_ratio, 0.0) <= 0.005
                      AND coalesce(h.source_warning_count, 0) = 0 THEN 'A'
                    WHEN coalesce(t.unresolved_product_mapping_count, 0) = 0
                      AND coalesce(h.incomplete_product_disclosure_count, 1) = 0
                      AND coalesce(h.share_class_conflict_market_value_ratio, 0.0) <= 0.005 THEN 'B'
                    ELSE 'C'
                END AS holding_quality_grade,
                CASE
                    WHEN p.qfq_close IS NOT NULL
                      AND pp.qfq_close IS NOT NULL
                      AND p.circulating_share_denominator IS NOT NULL
                      AND pp.price_observation_type = 'direct_trade_close'
                      AND p.source_price_null_reason IS NULL
                      AND pp.null_reason IS NULL
                      AND p.price_source IS NOT DISTINCT FROM pp.source THEN 'A'
                    WHEN p.qfq_close IS NOT NULL
                      AND pp.qfq_close IS NOT NULL
                      AND p.circulating_share_denominator IS NOT NULL
                      AND pp.price_observation_type = 'disclosure_implied_median_close'
                      AND (
                          pp.implied_price_observation_count < 3
                          OR coalesce(pp.implied_price_p95_relative_deviation, 1.0) > 0.01
                      ) THEN 'C'
                    WHEN p.qfq_close IS NOT NULL
                      AND pp.qfq_close IS NOT NULL
                      AND p.circulating_share_denominator IS NOT NULL THEN 'B'
                    WHEN (CASE WHEN p.qfq_close IS NULL THEN 1 ELSE 0 END
                        + CASE WHEN pp.qfq_close IS NULL THEN 1 ELSE 0 END
                        + CASE WHEN p.circulating_share_denominator IS NULL THEN 1 ELSE 0 END) = 1 THEN 'C'
                    WHEN (CASE WHEN p.qfq_close IS NULL THEN 1 ELSE 0 END
                        + CASE WHEN pp.qfq_close IS NULL THEN 1 ELSE 0 END
                        + CASE WHEN p.circulating_share_denominator IS NULL THEN 1 ELSE 0 END) >= 2 THEN 'D'
                    ELSE 'E'
                END AS valuation_quality_grade
            FROM staging.stock_product_metrics p
            LEFT JOIN staging.stock_share_metrics s USING (report_period_end, stock_code)
            LEFT JOIN staging.stock_holding_evidence h USING (report_period_end, stock_code)
            LEFT JOIN staging.stock_transition_evidence t USING (report_period_end, stock_code)
            LEFT JOIN core.fact_stock_period_price pp USING (report_period_end, stock_code)
        ), graded AS (
            SELECT *,
                CASE
                    WHEN holding_quality_grade >= valuation_quality_grade THEN holding_quality_grade
                    ELSE valuation_quality_grade
                END AS analysis_ready_grade
            FROM quality_inputs
        )
        SELECT
            *,
            add_product_count - reduce_product_count AS x_product,
            entered_top10_product_count - exited_top10_product_count AS y_product,
            add_share_count - reduce_share_count AS x_share,
            entered_top10_share_count - exited_top10_share_count AS y_share,
            top10_disclosed_shares / NULLIF(circulating_share_denominator, 0)
                AS top10_disclosed_shares_pct_circulating_shares,
            top10_disclosed_market_value / NULLIF(circulating_market_value, 0) AS top10_disclosed_mv_pct_circ_mv
        FROM graded
        """,
    )
    _create_table(
        conn,
        "mart.stock_period_continuity",
        """
        WITH strengths AS (
            SELECT
                report_period_end, stock_code,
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
            FROM staging.stock_period_base_metrics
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
              ON previous.stock_code = c.stock_code
             AND previous.report_period_end = pairs.previous_report_period_end
            LEFT JOIN strengths year_ago
              ON year_ago.stock_code = c.stock_code
             AND year_ago.report_period_end = c.report_period_end - INTERVAL 1 YEAR
        ), streak_groups AS (
            SELECT *,
                sum(CASE
                    WHEN is_positive_period
                     AND coalesce(previous_is_positive_period, FALSE)
                     AND previous_metric_period_end IS NOT NULL THEN 0
                    ELSE 1
                END) OVER (
                    PARTITION BY stock_code ORDER BY report_period_end
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ) AS positive_streak_group
            FROM compared
        )
        SELECT
            report_period_end,
            stock_code,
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
                PARTITION BY stock_code, positive_streak_group
                ORDER BY report_period_end ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            ) ELSE 0 END AS positive_streak_quarters,
            (
                SELECT count(*)
                FROM strengths latest
                WHERE latest.stock_code = streak_groups.stock_code
                  AND latest.report_period_end BETWEEN streak_groups.report_period_end - INTERVAL 9 MONTH
                      AND streak_groups.report_period_end
                  AND latest.is_positive_period
            ) AS positive_periods_latest4
        FROM streak_groups
        """,
    )
    conn.execute(
        f"ALTER TABLE mart.stock_period_continuity ADD COLUMN run_id VARCHAR DEFAULT {sql_literal(run_id)}"
    )
    conn.execute(
        f"ALTER TABLE mart.stock_period_continuity ADD COLUMN schema_version VARCHAR DEFAULT {sql_literal(SCHEMA_VERSION)}"
    )
    _create_table(
        conn,
        "mart.stock_period_metrics",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            b.*,
            c.* EXCLUDE (run_id, schema_version, report_period_end, stock_code, net_observed_capital_flow_qfq),
            c.positive_periods_latest4 AS recent_4_positive_period_count,
            CASE WHEN pairs.previous_report_period_end IS NULL OR previous.holder_product_count IS NULL THEN NULL
                 ELSE b.holder_product_count - previous.holder_product_count END AS holder_product_count_qoq_delta,
            CASE WHEN year_ago.holder_product_count IS NULL THEN NULL
                 ELSE b.holder_product_count - year_ago.holder_product_count END AS holder_product_count_yoy_delta,
            CASE WHEN f.stock_code IS NULL THEN 'not_run' ELSE 'scope_not_comparable' END AS verification_status,
            b.analysis_ready_grade AS quality_grade,
            f.f10_verification_status,
            f.calibration_source,
            f.f10_fetch_status,
            f.f10_reconcile_status,
            f.f10_abs_summary_market_value_pct_circ_mv_diff,
            f.correction_recommended,
            f.attribution_main_reason,
            f.attribution_secondary_reason
        FROM staging.stock_period_base_metrics b
        JOIN mart.stock_period_continuity c USING (report_period_end, stock_code)
        LEFT JOIN staging.top10_period_pairs pairs USING (report_period_end)
        LEFT JOIN staging.stock_period_base_metrics previous
          ON previous.stock_code = b.stock_code
         AND previous.report_period_end = pairs.previous_report_period_end
        LEFT JOIN staging.stock_period_base_metrics year_ago
          ON year_ago.stock_code = b.stock_code
         AND year_ago.report_period_end = b.report_period_end - INTERVAL 1 YEAR
        LEFT JOIN staging.f10_quality_metadata f USING (report_period_end, stock_code)
        """,
    )


def _create_marts_and_presentation(conn: duckdb.DuckDBPyConnection, *, run_id: str) -> None:
    _create_stock_marts(conn, run_id=run_id)
    _create_industry_marts(conn, run_id=run_id)
    _create_presentation(conn, run_id=run_id)
