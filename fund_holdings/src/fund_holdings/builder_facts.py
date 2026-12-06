"""Core fact builders: products, disclosures, prices, market reference (step 8i)."""

from __future__ import annotations

from pathlib import Path
import duckdb
from .company_tracking import _ENDPOINT_COLUMNS as _COMPANY_TRACKING_SOURCE_COLUMNS
from .normalization import (
    SCHEMA_VERSION,
    STANDARD_PERIODS,
    normalized_product_name_sql,
    product_identity_sql,
    now_utc,
    share_class_priority_sql,
    share_class_sql,
    sql_literal,
)
from .builder_common import SCHEMA_VERSION, _COMPANY_EVIDENCE_RELATIONS, _create_table, _period_values, _relation_schema

def _create_company_evidence(
    conn: duckdb.DuckDBPyConnection,
    *,
    company_tracking_dir: Path | None,
    report_period: str,
    run_id: str,
) -> None:
    """Copy optional company-side Parquets into isolated reference tables."""

    if (
        company_tracking_dir is not None
        and company_tracking_dir.exists()
        and not company_tracking_dir.is_dir()
    ):
        raise ValueError(f"company_tracking_dir must be a directory: {company_tracking_dir}")
    normalized_root = (
        company_tracking_dir / "normalized" / report_period.replace("-", "")
        if company_tracking_dir is not None
        else None
    )

    for endpoint, target_relation in _COMPANY_EVIDENCE_RELATIONS.items():
        expected_schema = _COMPANY_TRACKING_SOURCE_COLUMNS[endpoint]
        source_path = (
            normalized_root / f"{endpoint}.parquet"
            if normalized_root is not None
            else None
        )
        if source_path is not None and source_path.is_file():
            source_relation = f"read_parquet({sql_literal(source_path)})"
            actual_schema = _relation_schema(conn, source_relation)
            if actual_schema != expected_schema:
                raise ValueError(
                    f"company tracking schema mismatch for {endpoint}: "
                    f"expected {expected_schema!r}, observed {actual_schema!r}"
                )
            query = f"""
                SELECT
                    {sql_literal(run_id)}::VARCHAR AS run_id,
                    {sql_literal(SCHEMA_VERSION)}::VARCHAR AS schema_version,
                    *
                FROM {source_relation}
            """
        else:
            empty_columns = ",\n                    ".join(
                f"CAST(NULL AS {column_type}) AS {column_name}"
                for column_name, column_type in expected_schema
            )
            query = f"""
                SELECT
                    {sql_literal(run_id)}::VARCHAR AS run_id,
                    {sql_literal(SCHEMA_VERSION)}::VARCHAR AS schema_version,
                    {empty_columns}
                WHERE FALSE
            """
        _create_table(conn, target_relation, query)



def _create_directory_market_reference(
    conn: duckdb.DuckDBPyConnection,
    *,
    market_path: Path,
    run_id: str,
) -> str:
    """Normalize the complete CSV cache instead of reusing the sparse legacy reference."""

    market_files = sorted(market_path.glob("market_*.csv"))
    calendar_files = sorted(market_path.glob("trade_cal_*.csv"))
    if not market_files:
        raise FileNotFoundError(f"No market_*.csv files found under {market_path}")
    if not calendar_files:
        raise FileNotFoundError(f"No trade_cal_*.csv files found under {market_path}")

    market_glob = market_path / "market_*.csv"
    calendar_glob = market_path / "trade_cal_*.csv"
    checked_at = now_utc()
    _create_table(
        conn,
        "core.dim_trade_calendar",
        f"""
        SELECT DISTINCT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            strptime(cast(cal_date AS VARCHAR), '%Y%m%d')::DATE AS calendar_date,
            cast(is_open AS INTEGER) = 1 AS is_open,
            CASE
                WHEN cast(is_open AS INTEGER) = 1
                    THEN strptime(cast(cal_date AS VARCHAR), '%Y%m%d')::DATE
                ELSE strptime(cast(pretrade_date AS VARCHAR), '%Y%m%d')::DATE
            END AS expected_on_or_before_trade_date,
            exchange AS exchange_code
        FROM read_csv_auto({sql_literal(calendar_glob)}, union_by_name = true)
        """,
    )
    conn.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE market_cache_raw AS
        SELECT
            ts_code AS stock_code,
            strptime(cast(trade_date AS VARCHAR), '%Y%m%d')::DATE AS price_trade_date,
            close::DOUBLE AS raw_close,
            pre_close::DOUBLE AS prior_close,
            adj_factor::DOUBLE AS adjustment_factor,
            total_share::DOUBLE * 10000.0 AS total_shares,
            float_share::DOUBLE * 10000.0 AS float_shares,
            free_share::DOUBLE * 10000.0 AS free_float_shares,
            regexp_extract(filename, 'market_[0-9]{{8}}\\.csv$', 0) AS source_file
        FROM read_csv_auto(
            {sql_literal(market_glob)},
            union_by_name = true,
            filename = true
        )
        WHERE ts_code IS NOT NULL AND trade_date IS NOT NULL
        """
    )
    conn.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE market_cache_reference AS
        WITH latest AS (
            SELECT
                stock_code,
                arg_max(adjustment_factor, price_trade_date) AS latest_adj_factor,
                max(price_trade_date) AS latest_adj_date,
                arg_max(source_file, price_trade_date) AS latest_adj_file
            FROM market_cache_raw
            GROUP BY stock_code
        )
        SELECT
            r.stock_code,
            r.stock_code AS market_lookup_code,
            r.price_trade_date AS announcement_date,
            r.price_trade_date,
            0::BIGINT AS ann_date_gap_days,
            r.raw_close AS announcement_close_raw,
            r.prior_close AS announcement_pre_close,
            r.raw_close * r.adjustment_factor / nullif(l.latest_adj_factor, 0)
                AS announcement_close_qfq,
            r.adjustment_factor AS announcement_adj_factor,
            l.latest_adj_factor,
            r.total_shares AS effective_total_shares,
            r.float_shares AS effective_float_shares,
            r.free_float_shares AS effective_free_float_shares,
            'tushare_daily_basic_share_columns' AS share_denominator_source,
            r.source_file AS source_market_file,
            l.latest_adj_date AS source_latest_adj_date,
            l.latest_adj_file AS source_latest_adj_file,
            'tushare_complete_csv_cache' AS market_backfill_source,
            {sql_literal(checked_at)} AS created_at_utc
        FROM market_cache_raw r
        JOIN latest l USING (stock_code)
        """
    )
    conn.execute("DROP TABLE market_cache_raw")
    return "market_cache_reference"



def _create_empty_trade_calendar(conn: duckdb.DuckDBPyConnection, *, run_id: str) -> None:
    _create_table(
        conn,
        "core.dim_trade_calendar",
        f"""
        SELECT
            {sql_literal(run_id)}::VARCHAR AS run_id,
            {sql_literal(SCHEMA_VERSION)}::VARCHAR AS schema_version,
            NULL::DATE AS calendar_date,
            NULL::BOOLEAN AS is_open,
            NULL::DATE AS expected_on_or_before_trade_date,
            NULL::VARCHAR AS exchange_code
        WHERE FALSE
        """,
    )



def _create_stock_period_prices(
    conn: duckdb.DuckDBPyConnection,
    *,
    market_reference: str,
    run_id: str,
    standard_periods: tuple[str, ...] = STANDARD_PERIODS,
) -> None:
    """Materialize exact period-end prices with explicitly labeled next-open pre-close derivations."""

    period_values = _period_values(standard_periods)
    disclosure_columns = {
        row[0]
        for row in conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'core' AND table_name = 'fact_product_stock_disclosure'
            """
        ).fetchall()
    }
    if {"shares", "market_value"} <= disclosure_columns:
        disclosure_implied_ctes = """
        disclosure_implied_values AS (
            SELECT
                stock_code,
                report_period_end,
                market_value / NULLIF(shares, 0) AS implied_raw_close
            FROM core.fact_product_stock_disclosure
            WHERE shares IS NOT NULL
              AND shares <> 0
              AND market_value IS NOT NULL
              AND market_value / NULLIF(shares, 0) > 0
        ), disclosure_implied_medians AS (
            SELECT
                stock_code,
                report_period_end,
                count(*) AS implied_price_observation_count,
                median(implied_raw_close) AS implied_raw_close
            FROM disclosure_implied_values
            GROUP BY 1, 2
        ), disclosure_implied AS (
            SELECT
                m.stock_code,
                m.report_period_end,
                m.implied_price_observation_count,
                m.implied_raw_close,
                median(abs(v.implied_raw_close - m.implied_raw_close))
                    / NULLIF(abs(m.implied_raw_close), 0) AS implied_price_relative_mad,
                quantile_cont(abs(v.implied_raw_close - m.implied_raw_close), 0.95)
                    / NULLIF(abs(m.implied_raw_close), 0) AS implied_price_p95_relative_deviation
            FROM disclosure_implied_medians m
            JOIN disclosure_implied_values v USING (stock_code, report_period_end)
            GROUP BY 1, 2, 3, 4
        )
        """
    else:
        disclosure_implied_ctes = """
        disclosure_implied AS (
            SELECT
                NULL::VARCHAR AS stock_code,
                NULL::DATE AS report_period_end,
                NULL::BIGINT AS implied_price_observation_count,
                NULL::DOUBLE AS implied_raw_close,
                NULL::DOUBLE AS implied_price_relative_mad,
                NULL::DOUBLE AS implied_price_p95_relative_deviation
            WHERE FALSE
        )
        """
    _create_table(
        conn,
        "core.fact_stock_period_price",
        f"""
        WITH periods AS (
            SELECT col0 AS report_period_end FROM (VALUES {period_values})
        ), stock_universe AS (
            SELECT DISTINCT stock_code
            FROM staging.deduplicated_share_snapshot
        ), required AS (
            SELECT u.stock_code, p.report_period_end
            FROM stock_universe u
            CROSS JOIN periods p
        ), {disclosure_implied_ctes}, calendar_targets AS (
            SELECT
                r.stock_code,
                r.report_period_end,
                coalesce(
                    calendar_trade.actual_trade_date,
                    CASE WHEN r.report_period_end = DATE '2022-12-31' THEN DATE '2022-12-30' END
                ) AS period_end_trade_date
            FROM required r
            LEFT JOIN LATERAL (
                SELECT calendar_date AS actual_trade_date
                FROM core.dim_trade_calendar
                WHERE is_open
                  AND calendar_date <= r.report_period_end
                ORDER BY calendar_date DESC
                LIMIT 1
            ) calendar_trade ON TRUE
        ), price_candidates AS (
            SELECT
                t.stock_code,
                t.report_period_end,
                t.period_end_trade_date,
                next_open.next_open_trade_date,
                CASE
                    WHEN observed.announcement_close_raw IS NOT NULL THEN observed.announcement_close_raw
                    WHEN next_pre_close.stock_code IS NOT NULL THEN next_pre_close.announcement_pre_close
                    WHEN implied.stock_code IS NOT NULL THEN implied.implied_raw_close
                    ELSE NULL
                END AS raw_close,
                CASE
                    WHEN observed.announcement_close_raw IS NOT NULL THEN 'direct_trade_close'
                    WHEN next_pre_close.stock_code IS NOT NULL THEN 'derived_from_next_trade_pre_close'
                    WHEN implied.stock_code IS NOT NULL THEN 'disclosure_implied_median_close'
                    ELSE 'missing'
                END AS price_observation_type,
                CASE
                    WHEN observed.announcement_close_raw IS NOT NULL THEN coalesce(
                        observed.market_backfill_source, observed.source_market_file, observed.share_denominator_source
                    )
                    WHEN next_pre_close.stock_code IS NOT NULL AND t.report_period_end = DATE '2022-12-31'
                        THEN 'tushare_pre_close_derived_20221230_baseline'
                    WHEN next_pre_close.stock_code IS NOT NULL THEN 'tushare_pre_close_derived_next_open'
                    WHEN implied.stock_code IS NOT NULL THEN 'fund_disclosure_implied_median_close'
                    ELSE NULL
                END AS source,
                CASE
                    WHEN observed.announcement_close_raw IS NOT NULL THEN observed.source_market_file
                    ELSE next_pre_close.source_market_file
                END AS source_market_file,
                CASE WHEN next_pre_close.stock_code IS NOT NULL AND observed.announcement_close_raw IS NULL
                     THEN cast(next_pre_close.price_trade_date AS DATE) END AS pre_close_source_trade_date,
                implied.implied_price_observation_count,
                implied.implied_price_relative_mad,
                implied.implied_price_p95_relative_deviation,
                observed.announcement_adj_factor AS exact_adj_factor,
                observed.latest_adj_factor AS exact_latest_adj_factor,
                observed.source_latest_adj_date AS exact_qfq_anchor,
                next_pre_close.announcement_adj_factor AS next_pre_close_adj_factor,
                next_pre_close.latest_adj_factor AS next_pre_close_latest_adj_factor,
                next_pre_close.source_latest_adj_date AS next_pre_close_qfq_anchor,
                previous_factor.announcement_adj_factor AS previous_adj_factor,
                cast(previous_factor.price_trade_date AS DATE) AS previous_adj_factor_trade_date,
                previous_factor.latest_adj_factor AS previous_latest_adj_factor,
                previous_factor.source_latest_adj_date AS previous_qfq_anchor,
                next_factor.announcement_adj_factor AS next_adj_factor,
                cast(next_factor.price_trade_date AS DATE) AS next_adj_factor_trade_date,
                next_factor.latest_adj_factor AS next_latest_adj_factor,
                next_factor.source_latest_adj_date AS next_qfq_anchor
            FROM calendar_targets t
            LEFT JOIN LATERAL (
                SELECT m.*
                FROM {market_reference} m
                WHERE m.stock_code = t.stock_code
                  AND cast(m.price_trade_date AS DATE) = t.period_end_trade_date
                LIMIT 1
            ) observed ON TRUE
            LEFT JOIN LATERAL (
                SELECT min(calendar_date) AS next_open_trade_date
                FROM core.dim_trade_calendar
                WHERE is_open
                  AND calendar_date > t.period_end_trade_date
            ) next_open ON TRUE
            LEFT JOIN LATERAL (
                SELECT m.*
                FROM {market_reference} m
                WHERE m.stock_code = t.stock_code
                  AND cast(m.price_trade_date AS DATE) = next_open.next_open_trade_date
                  AND m.announcement_pre_close IS NOT NULL
                LIMIT 1
            ) next_pre_close ON TRUE
            LEFT JOIN disclosure_implied implied
              ON implied.stock_code = t.stock_code
             AND implied.report_period_end = t.report_period_end
            LEFT JOIN LATERAL (
                SELECT m.*
                FROM {market_reference} m
                WHERE m.stock_code = t.stock_code
                  AND cast(m.price_trade_date AS DATE) <= t.period_end_trade_date
                ORDER BY cast(m.price_trade_date AS DATE) DESC
                LIMIT 1
            ) previous_factor ON TRUE
            LEFT JOIN LATERAL (
                SELECT m.*
                FROM {market_reference} m
                WHERE m.stock_code = t.stock_code
                  AND cast(m.price_trade_date AS DATE) >= t.period_end_trade_date
                ORDER BY cast(m.price_trade_date AS DATE)
                LIMIT 1
            ) next_factor ON TRUE
        ), factor_selected AS (
            SELECT *,
                CASE
                    WHEN price_observation_type = 'direct_trade_close' THEN exact_adj_factor
                    WHEN price_observation_type = 'derived_from_next_trade_pre_close'
                      AND report_period_end = DATE '2022-12-31' THEN next_pre_close_adj_factor
                    WHEN price_observation_type = 'derived_from_next_trade_pre_close'
                      THEN next_pre_close_adj_factor
                    WHEN price_observation_type = 'disclosure_implied_median_close'
                      AND previous_adj_factor IS NOT NULL
                      AND next_adj_factor IS NOT NULL
                      AND abs(previous_adj_factor - next_adj_factor) <= 1e-8 * greatest(
                          1.0, abs(previous_adj_factor), abs(next_adj_factor)
                      ) THEN next_adj_factor
                    ELSE NULL
                END AS adj_factor,
                CASE
                    WHEN price_observation_type = 'direct_trade_close' THEN 'exact_trade_date'
                    WHEN price_observation_type = 'derived_from_next_trade_pre_close'
                      AND report_period_end = DATE '2022-12-31' THEN 'provisional_next_open_baseline'
                    WHEN price_observation_type = 'derived_from_next_trade_pre_close'
                      AND next_pre_close_adj_factor IS NOT NULL THEN 'exact_next_open_pre_close'
                    WHEN price_observation_type = 'disclosure_implied_median_close'
                      AND previous_adj_factor IS NOT NULL
                      AND next_adj_factor IS NOT NULL
                      AND abs(previous_adj_factor - next_adj_factor) <= 1e-8 * greatest(
                          1.0, abs(previous_adj_factor), abs(next_adj_factor)
                      ) THEN 'bracketing_cached_factors_agree'
                    WHEN raw_close IS NOT NULL THEN 'ambiguous_adjustment_factor'
                    ELSE 'missing'
                END AS adjustment_factor_source,
                coalesce(
                    exact_latest_adj_factor,
                    next_pre_close_latest_adj_factor,
                    next_latest_adj_factor,
                    previous_latest_adj_factor
                ) AS qfq_anchor_factor,
                cast(coalesce(
                    exact_qfq_anchor,
                    next_pre_close_qfq_anchor,
                    next_qfq_anchor,
                    previous_qfq_anchor
                ) AS DATE) AS qfq_anchor
            FROM price_candidates
        ), price_evidence AS (
            SELECT
                *,
                period_end_trade_date AS actual_trade_date,
                CASE
                    WHEN raw_close IS NULL THEN NULL
                    WHEN adj_factor IS NULL THEN NULL
                    WHEN qfq_anchor_factor IS NULL OR qfq_anchor_factor = 0 THEN NULL
                    ELSE raw_close * adj_factor / qfq_anchor_factor
                END AS qfq_close,
                price_observation_type <> 'direct_trade_close'
                    AND price_observation_type <> 'missing' AS price_is_derived,
                CASE
                    WHEN price_observation_type = 'derived_from_next_trade_pre_close'
                        THEN 'derived_from_next_open_pre_close:' || source_market_file
                    WHEN price_observation_type = 'disclosure_implied_median_close'
                        THEN 'derived_from_disclosure_market_value_divided_by_shares_median'
                    ELSE NULL
                END AS derivation_reason,
                CASE
                    WHEN price_observation_type = 'missing' THEN 'missing_exact_period_end_price'
                    WHEN raw_close IS NULL THEN 'missing_raw_close'
                    ELSE NULL
                END AS null_reason,
                CASE
                    WHEN raw_close IS NULL THEN 'missing_exact_period_end_price'
                    WHEN adj_factor IS NULL THEN 'ambiguous_adjustment_factor'
                    WHEN qfq_anchor_factor IS NULL OR qfq_anchor_factor = 0 THEN 'missing_qfq_anchor'
                    ELSE NULL
                END AS qfq_null_reason
            FROM factor_selected
        ), disclosure_dates AS (
            SELECT stock_code, report_period_end, max(aggregate_announcement_date) AS announcement_date
            FROM core.fact_product_stock_disclosure
            GROUP BY 1, 2
        ), enriched AS (
            SELECT
                p.*,
                d.announcement_date,
                a.price_trade_date AS announcement_actual_trade_date,
                a.qfq_close AS announcement_qfq_close
            FROM price_evidence p
            LEFT JOIN disclosure_dates d USING (stock_code, report_period_end)
            LEFT JOIN core.fact_stock_announcement_price a
              ON a.stock_code = p.stock_code
             AND a.announcement_date IS NOT DISTINCT FROM d.announcement_date
        ), period_pairs AS (
            SELECT
                report_period_end,
                lag(report_period_end) OVER (ORDER BY report_period_end) AS previous_report_period_end
            FROM periods
        )
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            c.stock_code,
            c.report_period_end,
            c.period_end_trade_date,
            c.actual_trade_date,
            c.raw_close,
            c.qfq_close,
            c.adj_factor,
            c.qfq_anchor,
            c.adjustment_factor_source,
            c.previous_adj_factor,
            c.next_adj_factor,
            c.previous_adj_factor_trade_date,
            c.next_adj_factor_trade_date,
            c.qfq_null_reason,
            c.source,
            c.source_market_file,
            c.pre_close_source_trade_date,
            c.implied_price_observation_count,
            c.implied_price_relative_mad,
            c.implied_price_p95_relative_deviation,
            c.price_observation_type,
            c.price_is_derived,
            c.derivation_reason,
            c.null_reason,
            c.announcement_date,
            c.announcement_actual_trade_date,
            c.announcement_qfq_close,
            CASE
                WHEN pairs.previous_report_period_end IS NULL THEN NULL
                WHEN c.qfq_close IS NULL OR previous.qfq_close IS NULL THEN NULL
                ELSE c.qfq_close / NULLIF(previous.qfq_close, 0) - 1.0
            END AS qoq_return,
            CASE
                WHEN pairs.previous_report_period_end IS NULL THEN 'no_prior_period_baseline'
                WHEN c.qfq_close IS NULL THEN coalesce(c.qfq_null_reason, 'current_period_qfq_close_unavailable')
                WHEN previous.qfq_close IS NULL THEN 'prior_period_' || coalesce(
                    previous.qfq_null_reason, 'qfq_close_unavailable'
                )
                WHEN previous.qfq_close = 0 THEN 'prior_period_qfq_close_zero'
                ELSE NULL
            END AS qoq_return_null_reason,
            CASE
                WHEN c.qfq_close IS NULL OR year_ago.qfq_close IS NULL THEN NULL
                ELSE c.qfq_close / NULLIF(year_ago.qfq_close, 0) - 1.0
            END AS yoy_return,
            CASE
                WHEN year_ago.stock_code IS NULL THEN 'missing_same_quarter_prior_year_price_row'
                WHEN c.qfq_close IS NULL THEN coalesce(c.qfq_null_reason, 'current_period_qfq_close_unavailable')
                WHEN year_ago.qfq_close IS NULL THEN 'prior_same_quarter_' || coalesce(
                    year_ago.qfq_null_reason, 'qfq_close_unavailable'
                )
                WHEN year_ago.qfq_close = 0 THEN 'prior_same_quarter_qfq_close_zero'
                ELSE NULL
            END AS yoy_return_null_reason,
            CASE
                WHEN pairs.previous_report_period_end IS NULL THEN NULL
                WHEN c.announcement_qfq_close IS NULL OR previous.announcement_qfq_close IS NULL THEN NULL
                ELSE c.announcement_qfq_close / NULLIF(previous.announcement_qfq_close, 0) - 1.0
            END AS announcement_to_announcement_return,
            CASE
                WHEN pairs.previous_report_period_end IS NULL THEN 'no_prior_period_baseline'
                WHEN c.announcement_qfq_close IS NULL THEN 'current_announcement_qfq_close_unavailable'
                WHEN previous.announcement_qfq_close IS NULL THEN 'prior_announcement_qfq_close_unavailable'
                WHEN previous.announcement_qfq_close = 0 THEN 'prior_announcement_qfq_close_zero'
                ELSE NULL
            END AS announcement_to_announcement_return_null_reason
        FROM enriched c
        JOIN period_pairs pairs USING (report_period_end)
        LEFT JOIN enriched previous
          ON previous.stock_code = c.stock_code
         AND previous.report_period_end = pairs.previous_report_period_end
        LEFT JOIN enriched year_ago
          ON year_ago.stock_code = c.stock_code
         AND year_ago.report_period_end = c.report_period_end - INTERVAL 1 YEAR
        """,
    )



def _create_products_and_disclosures(
    conn: duckdb.DuckDBPyConnection,
    *,
    run_id: str,
    market_reference: str,
    standard_periods: tuple[str, ...] = STANDARD_PERIODS,
) -> None:
    normalized_name = normalized_product_name_sql("fund_name")
    share_class = share_class_sql("fund_name")
    share_priority = share_class_priority_sql(share_class)
    identity = product_identity_sql("fund_company_namespace", "normalized_fund_name",
                                    "fund_share_code", "report_period_end")
    _create_table(
        conn,
        "staging.share_enriched",
        f"""
        WITH named AS (
            SELECT
                s.*,
                NULLIF(trim(fund_company), '') AS fund_company_namespace,
                {normalized_name} AS normalized_fund_name,
                {share_class} AS share_class,
                {share_priority} AS share_class_priority
            FROM staging.deduplicated_share_snapshot s
        )
        SELECT
            *,
            {identity} AS product_id
        FROM named
        """,
    )
    _create_table(
        conn,
        "staging.share_ranked",
        """
        SELECT
            e.*,
            row_number() OVER (
                PARTITION BY fund_share_code, report_period_end
                ORDER BY market_value DESC NULLS LAST, stock_code ASC
            ) AS share_rank
        FROM staging.share_enriched e
        """,
    )
    _create_table(
        conn,
        "audit.product_identity_pending",
        """
        SELECT DISTINCT fund_share_code, report_period_end, product_id,
               'missing_provider_name_or_company; isolated_by_share' AS reason
        FROM staging.share_enriched
        WHERE report_period_end > DATE '2026-03-31'
          AND (fund_company_namespace IS NULL OR normalized_fund_name = '')
        """,
    )
    _create_table(
        conn,
        "staging.product_group",
        """
        SELECT
            product_id,
            stock_code,
            report_period_end,
            count(*) AS share_class_row_count,
            count(DISTINCT fund_share_code) AS share_class_count,
            max(announcement_date) AS aggregate_announcement_date,
            min(shares) AS min_shares,
            max(shares) AS max_shares,
            min(market_value) AS min_market_value,
            max(market_value) AS max_market_value,
            CASE WHEN max(abs(shares)) = 0 THEN 0.0
                 ELSE (max(shares) - min(shares)) / max(abs(shares)) END AS shares_relative_spread,
            CASE WHEN max(abs(market_value)) = 0 THEN 0.0
                 ELSE (max(market_value) - min(market_value)) / max(abs(market_value)) END AS market_value_relative_spread
        FROM staging.share_ranked
        GROUP BY 1, 2, 3
        """,
    )
    _create_table(
        conn,
        "staging.product_representative",
        """
        SELECT product_id, stock_code, report_period_end, fund_share_code
        FROM (
            SELECT
                product_id, stock_code, report_period_end, fund_share_code,
                row_number() OVER (
                    PARTITION BY product_id, stock_code, report_period_end
                    ORDER BY share_class_priority ASC, fund_share_code ASC
                ) AS product_representative_rank
            FROM staging.share_ranked
        )
        WHERE product_representative_rank = 1
        """,
    )
    _create_table(
        conn,
        "audit.share_class_position_conflict",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            c.product_id, c.stock_code, c.report_period_end,
            r.fund_share_code AS representative_share_code,
            r.fund_name AS representative_share_name,
            c.share_class_count, c.share_class_row_count,
            c.min_shares, c.max_shares, c.shares_relative_spread,
            c.min_market_value, c.max_market_value, c.market_value_relative_spread,
            (c.shares_relative_spread > 0.005 OR c.market_value_relative_spread > 0.005) AS share_class_conflict
        FROM staging.product_group c
        JOIN staging.product_representative p USING (product_id, stock_code, report_period_end)
        JOIN staging.share_ranked r
          ON r.product_id = p.product_id
         AND r.stock_code = p.stock_code
         AND r.report_period_end = p.report_period_end
         AND r.fund_share_code = p.fund_share_code
        WHERE c.share_class_count > 1
        """,
    )
    _create_table(
        conn,
        "core.dim_fund_product",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            product_id,
            min(fund_company_namespace) AS fund_company_namespace,
            min(normalized_fund_name) AS product_name,
            min(fund_name) AS representative_product_name,
            min(fund_type) AS fund_type,
            min(fund_manager) AS fund_manager,
            count(DISTINCT fund_share_code) AS share_code_count,
            min(report_period_end) AS first_report_period_end,
            max(report_period_end) AS latest_report_period_end
        FROM staging.share_enriched
        GROUP BY product_id
        """,
    )
    _create_table(
        conn,
        "core.fact_stock_announcement_price",
        f"""
        WITH required AS (
            SELECT DISTINCT stock_code, aggregate_announcement_date
            FROM staging.product_group
        )
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            r.stock_code,
            r.aggregate_announcement_date AS announcement_date,
            cal.expected_on_or_before_trade_date AS market_calendar_trade_date,
            cast(m.price_trade_date AS DATE) AS price_trade_date,
            date_diff('day', cast(m.price_trade_date AS DATE), r.aggregate_announcement_date)
                AS announcement_trade_gap_days,
            m.announcement_close_raw AS raw_close,
            m.announcement_close_qfq AS qfq_close,
            m.announcement_adj_factor AS adjustment_factor,
            cast(m.source_latest_adj_date AS DATE) AS qfq_anchor_date,
            m.effective_float_shares AS circulating_share_denominator,
            m.announcement_close_raw * m.effective_float_shares AS circulating_market_value,
            coalesce(m.market_backfill_source, m.source_market_file, m.share_denominator_source)
                AS price_source,
            m.source_market_file,
            m.share_denominator_source,
            CASE
                WHEN r.aggregate_announcement_date IS NULL THEN 'missing_announcement_date'
                WHEN m.stock_code IS NULL THEN 'missing_cached_trade_on_or_before_announcement'
                WHEN m.announcement_close_raw IS NULL THEN 'missing_raw_close'
                WHEN m.announcement_close_qfq IS NULL THEN 'missing_qfq_close'
                WHEN m.effective_float_shares IS NULL THEN 'missing_circulating_share_denominator'
                ELSE NULL
            END AS price_null_reason
        FROM required r
        LEFT JOIN LATERAL (
            SELECT cal.expected_on_or_before_trade_date
            FROM core.dim_trade_calendar cal
            WHERE cal.exchange_code = 'SSE'
              AND cal.is_open
              AND cal.calendar_date <= r.aggregate_announcement_date
            ORDER BY cal.calendar_date DESC
            LIMIT 1
        ) cal ON TRUE
        LEFT JOIN LATERAL (
            SELECT m.*
            FROM {market_reference} m
            WHERE m.stock_code = r.stock_code
              AND cast(m.price_trade_date AS DATE) <= r.aggregate_announcement_date
            ORDER BY cast(m.price_trade_date AS DATE) DESC,
                     cast(m.announcement_date AS DATE) DESC
            LIMIT 1
        ) m ON TRUE
        """,
    )
    _create_table(
        conn,
        "core.fact_product_stock_disclosure",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            c.product_id,
            c.normalized_fund_name AS product_name,
            c.fund_company_namespace,
            c.fund_type,
            c.fund_manager,
            c.fund_share_code AS representative_share_code,
            c.fund_name AS representative_share_name,
            c.share_class AS representative_share_class,
            c.stock_code, c.stock_name, c.report_period_end,
            c.announcement_date AS representative_announcement_date,
            g.aggregate_announcement_date,
            c.asset_type, c.asset_category,
            c.shares AS representative_shares,
            c.market_value AS representative_market_value,
            c.shares,
            c.market_value,
            c.stock_mkv_ratio, c.stock_float_ratio, c.nav_pct,
            c.industry_l1_name, c.industry_l2_name, c.industry_l3_name, c.industry_source,
            c.concept_tags, c.concept_source,
            g.share_class_count, g.share_class_row_count,
            g.shares_relative_spread, g.market_value_relative_spread,
            (g.shares_relative_spread > 0.005 OR g.market_value_relative_spread > 0.005) AS share_class_conflict,
            m.price_trade_date,
            m.raw_close,
            m.qfq_close,
            m.adjustment_factor,
            m.qfq_anchor_date,
            m.circulating_share_denominator,
            m.circulating_market_value,
            CASE WHEN m.circulating_market_value IS NULL THEN NULL
                 ELSE c.market_value / NULLIF(m.circulating_market_value, 0) END
                 AS top10_disclosed_mv_pct_circ_mv,
            m.price_source,
            m.price_null_reason,
            c.provider, c.source_rank, c.source_row_number
        FROM staging.share_ranked c
        JOIN staging.product_group g USING (product_id, stock_code, report_period_end)
        JOIN staging.product_representative p
          ON p.product_id = c.product_id
         AND p.stock_code = c.stock_code
         AND p.report_period_end = c.report_period_end
         AND p.fund_share_code = c.fund_share_code
        LEFT JOIN core.fact_stock_announcement_price m
          ON m.stock_code = c.stock_code
         AND m.announcement_date IS NOT DISTINCT FROM g.aggregate_announcement_date
        """,
    )
    _create_stock_period_prices(
        conn,
        market_reference=market_reference,
        run_id=run_id,
        standard_periods=standard_periods,
    )
    _create_table(
        conn,
        "core.fact_share_stock_disclosure",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            c.product_id, c.normalized_fund_name AS product_name,
            c.fund_company_namespace, c.fund_share_code, c.fund_name AS share_name,
            c.share_class, c.share_class_priority,
            c.fund_share_code = p.representative_share_code AS is_product_representative,
            c.stock_code, c.stock_name, c.report_period_end, c.announcement_date,
            p.aggregate_announcement_date, c.share_rank,
            c.asset_type, c.asset_category, c.shares, c.market_value,
            c.stock_mkv_ratio, c.stock_float_ratio, c.nav_pct,
            c.industry_l1_name, c.industry_l2_name, c.industry_l3_name, c.industry_source,
            c.concept_tags, c.concept_source,
            p.price_trade_date, p.raw_close, p.qfq_close, p.adjustment_factor, p.qfq_anchor_date,
            p.circulating_share_denominator, p.circulating_market_value,
            CASE WHEN p.circulating_market_value IS NULL THEN NULL
                 ELSE c.market_value / NULLIF(p.circulating_market_value, 0) END
                 AS top10_disclosed_mv_pct_circ_mv,
            p.price_source, p.price_null_reason,
            c.provider, c.source_rank, c.source_row_number
        FROM staging.share_ranked c
        JOIN core.fact_product_stock_disclosure p
          ON p.product_id = c.product_id
         AND p.stock_code = c.stock_code
         AND p.report_period_end = c.report_period_end
        """,
    )
