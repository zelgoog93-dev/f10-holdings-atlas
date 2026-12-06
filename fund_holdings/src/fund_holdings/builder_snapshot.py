"""Snapshot, coverage, reconciliation and metadata staging (step 8i)."""

from __future__ import annotations

from pathlib import Path

import duckdb

from .builder_common import (
    BUILDER_VERSION,
    SCHEMA_VERSION,
    _CONFIRMED_COVERAGE_STATUSES,
    _FUND_REFERENCE_FIELDS,
    _STOCK_REFERENCE_FIELDS,
    _create_table,
    _relation_schema,
    _release_exclusion_reason,
    _source_rank_sql,
)
from .normalization import (
    PUBLISHED_END_PERIOD,
    STANDARD_PERIODS,
    sql_dates,
    sql_literal,
)


_FUND_IDENTITY_REFERENCE_FIELDS = frozenset({"fund_name", "fund_company"})


def _reference_field_projections(
    fields: tuple[str, ...],
    *,
    source_alias: str,
    reference_alias: str,
    prefer_reference: bool,
) -> list[str]:
    """Return explicit source/reference precedence projections for enrichment fields."""

    preferred, fallback = (
        (reference_alias, source_alias) if prefer_reference else (source_alias, reference_alias)
    )
    return [
        f"coalesce({preferred}.{field}, {fallback}.{field}) AS {field}" for field in fields
    ]

def _read_only_supplemental_relation(snapshot_path: Path) -> str:
    if not snapshot_path.is_file():
        raise FileNotFoundError(f"supplemental_snapshot does not exist: {snapshot_path}")
    if snapshot_path.suffix.lower() not in {".parquet", ".pq"}:
        raise ValueError("supplemental_snapshot must be a Parquet file")
    return f"read_parquet({sql_literal(snapshot_path)})"



def _read_only_coverage_relation(coverage_path: Path) -> str:
    if not coverage_path.is_file():
        raise FileNotFoundError(f"supplemental_coverage does not exist: {coverage_path}")
    if coverage_path.suffix.lower() not in {".parquet", ".pq"}:
        raise ValueError("supplemental_coverage must be a Parquet file")
    return f"read_parquet({sql_literal(coverage_path)})"



def _supplemental_enrichment_query(
    *,
    available_columns: set[str],
    max_period_end: str,
) -> str:
    stock_fields = tuple(field for field in _STOCK_REFERENCE_FIELDS if field in available_columns)
    fund_fields = tuple(field for field in _FUND_REFERENCE_FIELDS if field in available_columns)
    if not stock_fields and not fund_fields:
        return "SELECT * FROM staging.supplemental_snapshot_raw"

    order_columns = ["report_period_end DESC"]
    if "announcement_date" in available_columns:
        order_columns.append("announcement_date DESC NULLS LAST")
    if "source_row_number" in available_columns:
        order_columns.append("source_row_number DESC NULLS LAST")
    order_columns.extend(("stock_code ASC", "fund_share_code ASC"))
    ordered = ", ".join(order_columns)
    ctes: list[str] = []
    joins: list[str] = []
    replacements: list[str] = []

    if stock_fields and "stock_code" in available_columns:
        field_sql = ",\n                ".join(
            f"first({field} ORDER BY {ordered}) FILTER (WHERE {field} IS NOT NULL) AS {field}"
            for field in stock_fields
        )
        ctes.append(
            f"""
            stock_reference AS (
                SELECT stock_code, {field_sql}
                FROM legacy.research.fund_holding_snapshot_ready
                WHERE report_period_end < DATE {sql_literal(max_period_end)}
                GROUP BY stock_code
            )
            """
        )
        joins.append("LEFT JOIN stock_reference stock_ref USING (stock_code)")
        replacements.extend(
            _reference_field_projections(
                stock_fields,
                source_alias="s",
                reference_alias="stock_ref",
                prefer_reference=False,
            )
        )

    if fund_fields and "fund_share_code" in available_columns:
        field_sql = ",\n                ".join(
            f"first({field} ORDER BY {ordered}) FILTER (WHERE {field} IS NOT NULL) AS {field}"
            for field in fund_fields
        )
        ctes.append(
            f"""
            fund_reference AS (
                SELECT fund_share_code, {field_sql}
                FROM legacy.research.fund_holding_snapshot_ready
                WHERE report_period_end < DATE {sql_literal(max_period_end)}
                GROUP BY fund_share_code
            )
            """
        )
        joins.append("LEFT JOIN fund_reference fund_ref USING (fund_share_code)")
        # The share code is the stable fund identity: prefer the legacy reference
        # name/company for share codes that exist in the authoritative history, so
        # the supplemental product_id stays continuous with prior quarters (the
        # provider's current full company name and renamed fund titles would
        # otherwise re-hash every product as "new" — the 221/6,209 pairing bug).
        identity_fields = tuple(
            field for field in fund_fields if field in _FUND_IDENTITY_REFERENCE_FIELDS
        )
        descriptive_fields = tuple(
            field for field in fund_fields if field not in _FUND_IDENTITY_REFERENCE_FIELDS
        )
        replacements.extend(
            _reference_field_projections(
                identity_fields,
                source_alias="s",
                reference_alias="fund_ref",
                prefer_reference=True,
            )
        )
        replacements.extend(
            _reference_field_projections(
                descriptive_fields,
                source_alias="s",
                reference_alias="fund_ref",
                prefer_reference=False,
            )
        )

    return f"""
        WITH {','.join(ctes)}
        SELECT s.* REPLACE ({', '.join(replacements)})
        FROM staging.supplemental_snapshot_raw s
        {' '.join(joins)}
    """



def _create_source_snapshot(
    conn: duckdb.DuckDBPyConnection,
    *,
    supplemental_snapshot: Path | None,
    max_period_end: str = PUBLISHED_END_PERIOD,
) -> None:
    """Materialize the configured read-only source union after exact schema validation."""

    legacy_relation = "legacy.research.fund_holding_snapshot_ready"
    source_query = f"SELECT * FROM {legacy_relation}"
    if supplemental_snapshot is not None:
        supplemental_relation = _read_only_supplemental_relation(supplemental_snapshot)
        legacy_schema = _relation_schema(conn, legacy_relation)
        supplemental_schema = _relation_schema(conn, supplemental_relation)
        if supplemental_schema != legacy_schema:
            raise ValueError(
                "supplemental_snapshot schema must exactly match "
                "legacy.research.fund_holding_snapshot_ready; "
                f"legacy={legacy_schema!r}; supplemental={supplemental_schema!r}"
            )
        _create_table(conn, "staging.supplemental_snapshot_raw", f"SELECT * FROM {supplemental_relation}")
        enrichment_query = _supplemental_enrichment_query(
            available_columns={name for name, _ in legacy_schema},
            max_period_end=max_period_end,
        )
        _create_table(conn, "staging.supplemental_snapshot", enrichment_query)
        source_query = f"{source_query} UNION ALL SELECT * FROM staging.supplemental_snapshot"
    _create_table(conn, "staging.source_snapshot", source_query)



def _create_disclosure_coverage(
    conn: duckdb.DuckDBPyConnection,
    *,
    supplemental_coverage: Path,
    max_period_end: str,
) -> None:
    """Preserve share-level coverage and derive fail-closed product confirmation."""

    coverage_relation = _read_only_coverage_relation(supplemental_coverage)
    coverage_columns = {name for name, _ in _relation_schema(conn, coverage_relation)}
    required = {"fund_share_code", "report_period_end", "coverage_status", "row_count"}
    missing = sorted(required - coverage_columns)
    if missing:
        raise ValueError(f"supplemental_coverage is missing required columns: {missing}")
    reserved = {
        "product_id",
        "disclosure_status",
        "confirmed_current_disclosure",
        "is_empty_result",
        "fetch_row_count",
    }
    collisions = sorted(reserved & coverage_columns)
    if collisions:
        raise ValueError(f"supplemental_coverage contains reserved derived columns: {collisions}")

    _create_table(conn, "staging.fund_disclosure_coverage_raw", f"SELECT * FROM {coverage_relation}")
    statuses = ", ".join(sql_literal(status) for status in _CONFIRMED_COVERAGE_STATUSES)
    confirmation_terms = [
        f"upper(coalesce(cast(r.coverage_status AS VARCHAR), '')) IN ({statuses})",
    ]
    for column in ("disclosure_confirmed", "is_confirmed_disclosure"):
        if column in coverage_columns:
            confirmation_terms.append(f"coalesce(r.{column}, FALSE)")
    confirmation = " OR ".join(confirmation_terms)
    _create_table(
        conn,
        "staging.mapped_fund_disclosure_coverage",
        f"""
        WITH share_product_map AS (
            SELECT
                fund_share_code,
                first(product_id ORDER BY report_period_end DESC, product_id ASC) AS product_id
            FROM core.fact_share_stock_disclosure
            WHERE fund_share_code IS NOT NULL AND product_id IS NOT NULL
            GROUP BY fund_share_code
        )
        SELECT
            r.*,
            m.product_id,
            CASE upper(coalesce(cast(r.coverage_status AS VARCHAR), ''))
                WHEN 'DISCLOSED_A_SHARE' THEN 'DISCLOSED_WITH_A_SHARE_ROWS'
                WHEN 'DISCLOSED_NO_A_SHARE' THEN 'DISCLOSED_NO_A_SHARE_ROWS'
                ELSE upper(coalesce(cast(r.coverage_status AS VARCHAR), ''))
            END AS disclosure_status,
            ({confirmation}) OR EXISTS (
                SELECT 1
                FROM core.fact_share_stock_disclosure current
                WHERE current.fund_share_code = r.fund_share_code
                  AND current.report_period_end = r.report_period_end
            ) AS confirmed_current_disclosure,
            NOT ({confirmation}) AND coalesce(r.row_count, 0) = 0 AS is_empty_result,
            coalesce(r.row_count, 0)::BIGINT AS fetch_row_count
        FROM staging.fund_disclosure_coverage_raw r
        LEFT JOIN share_product_map m USING (fund_share_code)
        """,
    )
    _create_table(
        conn,
        "staging.share_disclosure_coverage",
        f"""
        WITH raw_coverage AS (
            SELECT
                fund_share_code,
                product_id,
                report_period_end,
                first(
                    disclosure_status
                    ORDER BY confirmed_current_disclosure DESC, fetch_row_count DESC, fund_share_code
                ) AS disclosure_status,
                bool_or(confirmed_current_disclosure) AS confirmed_current_disclosure,
                bool_and(is_empty_result) AS is_empty_result,
                sum(fetch_row_count)::BIGINT AS fetch_row_count,
                count(*)::BIGINT AS raw_coverage_row_count
            FROM staging.mapped_fund_disclosure_coverage
            WHERE product_id IS NOT NULL
            GROUP BY 1, 2, 3
        ), current_share AS (
            SELECT
                fund_share_code,
                product_id,
                report_period_end,
                count(*)::BIGINT AS current_holding_row_count
            FROM core.fact_share_stock_disclosure
            WHERE report_period_end = DATE {sql_literal(max_period_end)}
            GROUP BY 1, 2, 3
        ), keys AS (
            SELECT fund_share_code, product_id, report_period_end FROM raw_coverage
            UNION
            SELECT fund_share_code, product_id, report_period_end FROM current_share
        )
        SELECT
            k.fund_share_code,
            k.product_id,
            k.report_period_end,
            CASE WHEN coalesce(current.current_holding_row_count, 0) > 0
                 THEN 'DISCLOSED_WITH_A_SHARE_ROWS'
                 ELSE raw.disclosure_status END AS disclosure_status,
            coalesce(current.current_holding_row_count, 0) > 0
                OR coalesce(raw.confirmed_current_disclosure, FALSE)
                AS confirmed_current_disclosure,
            coalesce(current.current_holding_row_count, 0) = 0
                AND coalesce(raw.is_empty_result, TRUE) AS is_empty_result,
            CASE WHEN coalesce(current.current_holding_row_count, 0) > 0
                 THEN greatest(coalesce(raw.fetch_row_count, 0), current.current_holding_row_count)
                 ELSE coalesce(raw.fetch_row_count, 0) END::BIGINT AS fetch_row_count,
            coalesce(raw.raw_coverage_row_count, 0)::BIGINT AS raw_coverage_row_count,
            coalesce(current.current_holding_row_count, 0)::BIGINT AS current_holding_row_count
        FROM keys k
        LEFT JOIN raw_coverage raw USING (fund_share_code, product_id, report_period_end)
        LEFT JOIN current_share current USING (fund_share_code, product_id, report_period_end)
        """,
    )
    _create_table(
        conn,
        "staging.fund_disclosure_coverage",
        """
        SELECT
            product_id,
            report_period_end,
            first(
                disclosure_status
                ORDER BY confirmed_current_disclosure DESC, fetch_row_count DESC, fund_share_code
            ) AS disclosure_status,
            bool_or(confirmed_current_disclosure) AS confirmed_current_disclosure,
            bool_and(is_empty_result) AS is_empty_result,
            sum(fetch_row_count)::BIGINT AS fetch_row_count,
            sum(raw_coverage_row_count)::BIGINT AS raw_coverage_row_count,
            sum(current_holding_row_count)::BIGINT AS current_holding_row_count,
            list(fund_share_code ORDER BY fund_share_code) AS fund_share_codes
        FROM staging.share_disclosure_coverage
        GROUP BY 1, 2
        """,
    )



def _create_supplemental_source_reconciliation(conn: duckdb.DuckDBPyConnection) -> None:
    _create_table(
        conn,
        "staging.supplemental_source_reconciliation",
        """
        WITH source_keys AS (
            SELECT DISTINCT fund_share_code, stock_code, report_period_end
            FROM staging.supplemental_snapshot_raw
        ), source_counts AS (
            -- The published fact grain is one row per share, stock, and period.
            -- Repeated announcement versions remain visible in
            -- audit.snapshot_duplicate_conflict, but must not inflate the
            -- source side of this fact-grain reconciliation.
            SELECT report_period_end, count(*)::BIGINT AS source_row_count
            FROM source_keys
            GROUP BY report_period_end
        ), matched_counts AS (
            SELECT source.report_period_end, count(*)::BIGINT AS fact_row_count
            FROM source_keys source
            JOIN core.fact_share_stock_disclosure fact
              ON fact.fund_share_code = source.fund_share_code
             AND fact.stock_code = source.stock_code
             AND fact.report_period_end = source.report_period_end
            GROUP BY source.report_period_end
        )
        SELECT
            source.report_period_end,
            source.source_row_count,
            coalesce(matched.fact_row_count, 0)::BIGINT AS fact_row_count
        FROM source_counts source
        LEFT JOIN matched_counts matched USING (report_period_end)
        """,
    )



def _create_metadata_tables(
    conn: duckdb.DuckDBPyConnection,
    *,
    run_id: str,
    started_at: str,
    legacy_path: Path,
    market_path: Path,
    market_cache_mode: str,
    market_source_name: str,
    target_path: Path,
    release_status: str = "INTERIM_COMPLETE",
    max_period_end: str = PUBLISHED_END_PERIOD,
    supplemental_snapshot: Path | None = None,
    supplemental_coverage: Path | None = None,
) -> None:
    _create_table(
        conn,
        "meta.schema_version",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            {sql_literal(BUILDER_VERSION)} AS builder_version,
            {sql_literal(started_at)} AS built_at_utc
        """,
    )
    _create_table(
        conn,
        "meta.run_manifest",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            'BUILDING' AS status,
            {sql_literal(release_status)} AS release_status,
            DATE {sql_literal(max_period_end)} AS max_period_end,
            {sql_literal(started_at)} AS started_at,
            CAST(NULL AS VARCHAR) AS completed_at,
            {sql_literal(legacy_path)} AS legacy_db_path,
            {sql_literal(market_path)} AS market_cache_path,
            {sql_literal(market_cache_mode)} AS market_cache_mode,
            {sql_literal(target_path)} AS output_db_path,
            {sql_literal(supplemental_snapshot) if supplemental_snapshot else 'NULL'}::VARCHAR AS supplemental_snapshot_path,
            {sql_literal(supplemental_coverage) if supplemental_coverage else 'NULL'}::VARCHAR AS supplemental_coverage_path,
            CAST(NULL AS BIGINT) AS source_snapshot_rows,
            CAST(NULL AS BIGINT) AS standard_input_rows,
            CAST(NULL AS BIGINT) AS excluded_nonstandard_rows,
            CAST(NULL AS BIGINT) AS excluded_after_2026q1_rows,
            CAST(NULL AS BIGINT) AS excluded_after_release_cap_rows,
            CAST(NULL AS BIGINT) AS duplicate_key_count,
            CAST(NULL AS BIGINT) AS duplicate_loser_count,
            CAST(NULL AS BIGINT) AS duplicate_announcement_date_change_count,
            CAST(NULL AS BIGINT) AS duplicate_share_change_count,
            CAST(NULL AS BIGINT) AS duplicate_market_value_change_count,
            CAST(NULL AS BIGINT) AS duplicate_max_announcement_lag_days,
            CAST(NULL AS BIGINT) AS f10_quality_metadata_rows,
            CAST(NULL AS VARCHAR) AS normal_audit_sha256,
            CAST(NULL AS VARCHAR) AS hard_audit_sha256
        """,
    )
    _create_table(
        conn,
        "meta.legacy_source_metadata",
        f"""
        SELECT {sql_literal(run_id)} AS run_id, {sql_literal(SCHEMA_VERSION)} AS schema_version,
               'legacy.research.fund_holding_snapshot_ready' AS source_name,
               'v2_snapshot_source' AS usage
        UNION ALL
        SELECT {sql_literal(run_id)}, {sql_literal(SCHEMA_VERSION)},
               {sql_literal(market_source_name)}, 'price_and_denominator_source'
        UNION ALL
        SELECT {sql_literal(run_id)}, {sql_literal(SCHEMA_VERSION)},
               'legacy.research.stock_report_period_trend_calibrated', 'quality_metadata_only'
        UNION ALL
        SELECT {sql_literal(run_id)}, {sql_literal(SCHEMA_VERSION)},
               'legacy position-change and trend tables', 'metadata_only_not_presentation'
        UNION ALL
        SELECT {sql_literal(run_id)}, {sql_literal(SCHEMA_VERSION)},
               {sql_literal(supplemental_snapshot) if supplemental_snapshot else sql_literal('not_configured')},
               'supplemental_snapshot_source'
        UNION ALL
        SELECT {sql_literal(run_id)}, {sql_literal(SCHEMA_VERSION)},
               {sql_literal(supplemental_coverage) if supplemental_coverage else sql_literal('not_configured')},
               'supplemental_coverage_source'
        """,
    )
    _create_table(
        conn,
        "meta.release_metadata",
        f"""
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            {sql_literal(release_status)} AS release_status,
            DATE {sql_literal(max_period_end)} AS max_period_end,
            {sql_literal(supplemental_snapshot) if supplemental_snapshot else 'NULL'}::VARCHAR AS supplemental_snapshot_path,
            {sql_literal(supplemental_coverage) if supplemental_coverage else 'NULL'}::VARCHAR AS supplemental_coverage_path
        """,
    )



def _create_scoped_snapshot(
    conn: duckdb.DuckDBPyConnection,
    *,
    run_id: str,
    standard_periods: tuple[str, ...] = STANDARD_PERIODS,
    max_period_label: str = "2026Q1",
    supplemental_snapshot: Path | None = None,
) -> None:
    periods = sql_dates(standard_periods)
    rank = _source_rank_sql()
    exclusion_reason = _release_exclusion_reason(max_period_label)
    _create_source_snapshot(
        conn,
        supplemental_snapshot=supplemental_snapshot,
        max_period_end=standard_periods[-1],
    )
    _create_table(
        conn,
        "staging.scoped_snapshot",
        f"""
        SELECT *
        FROM staging.source_snapshot
        WHERE report_period_end IN ({periods})
        """,
    )
    _create_table(
        conn,
        "staging.deduplicated_share_snapshot",
        f"""
        WITH ranked AS (
            SELECT
                s.*,
                {rank} AS source_rank_order,
                row_number() OVER (
                    PARTITION BY fund_share_code, stock_code, report_period_end
                    ORDER BY announcement_date DESC NULLS LAST,
                             {rank} ASC,
                             coalesce(source_row_number, -1) DESC
                ) AS duplicate_rank
            FROM staging.scoped_snapshot s
        )
        SELECT * EXCLUDE (duplicate_rank)
        FROM ranked
        WHERE duplicate_rank = 1
        """,
    )
    _create_table(
        conn,
        "audit.snapshot_duplicate_conflict",
        f"""
        WITH ranked AS (
            SELECT
                s.*,
                {rank} AS source_rank_order,
                row_number() OVER (
                    PARTITION BY fund_share_code, stock_code, report_period_end
                    ORDER BY announcement_date DESC NULLS LAST,
                             {rank} ASC,
                             coalesce(source_row_number, -1) DESC
                ) AS duplicate_rank,
                first_value(announcement_date) OVER (
                    PARTITION BY fund_share_code, stock_code, report_period_end
                    ORDER BY announcement_date DESC NULLS LAST,
                             {rank} ASC,
                             coalesce(source_row_number, -1) DESC
                ) AS winner_announcement_date,
                first_value(shares) OVER (
                    PARTITION BY fund_share_code, stock_code, report_period_end
                    ORDER BY announcement_date DESC NULLS LAST,
                             {rank} ASC,
                             coalesce(source_row_number, -1) DESC
                ) AS winner_shares,
                first_value(market_value) OVER (
                    PARTITION BY fund_share_code, stock_code, report_period_end
                    ORDER BY announcement_date DESC NULLS LAST,
                             {rank} ASC,
                             coalesce(source_row_number, -1) DESC
                ) AS winner_market_value,
                first_value(source_row_number) OVER (
                    PARTITION BY fund_share_code, stock_code, report_period_end
                    ORDER BY announcement_date DESC NULLS LAST,
                             {rank} ASC,
                             coalesce(source_row_number, -1) DESC
                ) AS winner_source_row_number
            FROM staging.scoped_snapshot s
        )
        SELECT
            {sql_literal(run_id)} AS run_id,
            {sql_literal(SCHEMA_VERSION)} AS schema_version,
            'duplicate_loser' AS audit_reason,
            fund_share_code, stock_code, report_period_end, announcement_date, source_rank,
            source_rank_order, source_row_number, shares, market_value,
            winner_announcement_date, winner_shares, winner_market_value,
            winner_source_row_number, duplicate_rank
        FROM ranked
        WHERE duplicate_rank > 1
        UNION ALL
        SELECT
            {sql_literal(run_id)}, {sql_literal(SCHEMA_VERSION)},
            CASE WHEN report_period_end > DATE {sql_literal(standard_periods[-1])}
                 THEN {sql_literal(exclusion_reason)} ELSE 'excluded_nonstandard_period' END,
            fund_share_code, stock_code, report_period_end, announcement_date, source_rank,
            {rank}, source_row_number, shares, market_value,
            CAST(NULL AS DATE), CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE),
            CAST(NULL AS BIGINT), CAST(NULL AS BIGINT)
        FROM staging.source_snapshot
        WHERE report_period_end NOT IN ({periods})
        """,
    )
