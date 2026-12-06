"""Base-release verification, metadata, taxonomy and V2.1 authority marts (step 8j)."""

from __future__ import annotations

import duckdb
from .institution_config import (
    BASE_SCHEMA_VERSION,
    INSTITUTION_SCHEMA_VERSION,
    InstitutionConfig,
    InstitutionConfigError,
    load_institution_config,
    sha256_file,
    verify_base_sha256,
)
from .dbutil import quote_identifier as _identifier, sql_literal as _sql_literal
from .institutions import InstitutionSubtype, InstitutionTopClass, TRUTH_TABLE
from .dbutil import relation_accessible as _relation_exists, relation_columns as _db_relation_columns
from .fileutil import write_json_atomic as _fu_write_json_atomic, write_parquet_atomic as _fu_write_parquet_atomic
from .timeutil import new_run_id as _tu_new_run_id, now_utc as _now_utc, safe_run_id as _safe_run_id
from .holder_names import normalize_holder_name as _canonical_normalize_holder_name
from .institution_ddl import BUILDER_VERSION, PUBLIC_SCOPE, PUBLIC_SCOPE_FAMILY, PUBLIC_SOURCE_AUTHORITY
from .institution_load import _relation_columns, _require_relation_columns, _source_date, _source_number, _source_text

def _materialize_taxonomy(connection: duckdb.DuckDBPyConnection) -> None:
    rows = []
    for subtype in InstitutionSubtype:
        entry = TRUTH_TABLE[subtype]
        flags = entry.flags
        rows.append(
            (
                subtype.value,
                entry.top_class.value,
                flags.is_external_institution,
                flags.is_long_term_capital,
                flags.is_active_secondary_market,
                flags.is_employee_internal_capital,
                flags.is_count_eligible,
            )
        )
    connection.executemany(
        "INSERT INTO staging.institution_taxonomy VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )



def _create_metadata(
    connection: duckdb.DuckDBPyConnection,
    *,
    config: InstitutionConfig,
    run_id: str,
    started_at: str,
    base_release: dict[str, str | None],
    base_sha256: str,
    normalized_parquet_count: int,
) -> None:
    connection.execute(
        "INSERT INTO meta.institution_schema_version VALUES (?, ?, ?, ?, ?)",
        [run_id, INSTITUTION_SCHEMA_VERSION, BASE_SCHEMA_VERSION, BUILDER_VERSION, started_at],
    )
    connection.execute(
        "INSERT INTO meta.institution_run_manifest "
        "(run_id, institution_schema_version, base_schema_version, status, release_status, started_at, "
        "base_db_path, output_db_path, base_sha256, normalized_parquet_count) VALUES (?, ?, ?, 'BUILDING', "
        "'NOT_BUILT', ?, ?, ?, ?, ?)",
        [
            run_id,
            INSTITUTION_SCHEMA_VERSION,
            BASE_SCHEMA_VERSION,
            started_at,
            str(config.base_db),
            str(config.output_db),
            base_sha256,
            normalized_parquet_count,
        ],
    )
    connection.execute(
        "INSERT INTO meta.base_warehouse_reference VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            run_id,
            INSTITUTION_SCHEMA_VERSION,
            str(config.base_db),
            base_sha256,
            BASE_SCHEMA_VERSION,
            base_release["run_id"],
            base_release["status"],
            started_at,
        ],
    )



def _verify_base_release(connection: duckdb.DuckDBPyConnection) -> dict[str, str | None]:
    versions = connection.execute("SELECT DISTINCT schema_version FROM base.meta.schema_version").fetchall()
    if {row[0] for row in versions} != {BASE_SCHEMA_VERSION}:
        raise ValueError("Institution sidecar requires a published V2.1 base schema")
    manifest_columns = _relation_columns(connection, "base.meta.run_manifest")
    for required in ("run_id", "status", "schema_version"):
        if required not in manifest_columns:
            raise ValueError(f"V2.1 base manifest is missing {required}")
    order_column = next(
        (manifest_columns[name] for name in ("completed_at", "published_at", "updated_at", "run_id") if name in manifest_columns),
        None,
    )
    assert order_column is not None
    row = connection.execute(
        f"SELECT \"{manifest_columns['run_id']}\", \"{manifest_columns['status']}\", "
        f"\"{manifest_columns['schema_version']}\" FROM base.meta.run_manifest "
        f"ORDER BY \"{order_column}\" DESC LIMIT 1"
    ).fetchone()
    if row is None or row[1] != "PASSED" or row[2] != BASE_SCHEMA_VERSION:
        raise ValueError("Institution sidecar requires the latest V2.1 base manifest to be PASSED")
    _require_relation_columns(
        connection,
        "base.core.fact_product_stock_disclosure",
        ("product_id", "product_name", "representative_share_code", "representative_share_name", "stock_code", "report_period_end", "shares", "market_value"),
    )
    return {"run_id": str(row[0]) if row[0] is not None else None, "status": str(row[1])}



def _create_public_authority(
    connection: duckdb.DuckDBPyConnection,
    *,
    config: InstitutionConfig,
    run_id: str,
) -> None:
    columns = _relation_columns(connection, "base.core.fact_product_stock_disclosure")
    source = "base.core.fact_product_stock_disclosure"
    _create_v21_product_registry(connection)
    expressions = {
        "report_period_end": _source_date(columns, "report_period_end"),
        "stock_code": _source_text(columns, "stock_code"),
        "stock_name": _source_text(columns, "stock_name"),
        "industry_l2_name": _source_text(columns, "industry_l2_name"),
        "concept_tags": _source_text(columns, "concept_tags"),
        "product_id": _source_text(columns, "product_id"),
        "product_name": _source_text(columns, "product_name"),
        "representative_share_code": _source_text(columns, "representative_share_code"),
        "representative_share_name": _source_text(columns, "representative_share_name"),
        "fund_manager": _source_text(columns, "fund_manager"),
        "fund_company_namespace": _source_text(columns, "fund_company_namespace"),
        "fund_type": _source_text(columns, "fund_type", "product_type", "investment_type", "fund_category"),
        "observed_shares": _source_number(columns, "shares"),
        "observed_market_value": _source_number(columns, "market_value"),
    }
    fund_type_descriptor = f"lower(coalesce({expressions['fund_type']}, ''))"
    product_descriptor = (
        "lower(concat_ws(' ', "
        f"{expressions['product_name']}, {expressions['representative_share_name']}, {expressions['fund_type']}))"
    )
    index_marker = "(etf|index|指数|交易型开放式指数|指数增强|联接)"
    active_marker = "(active|主动|股票型|混合型|灵活配置|偏股|量化对冲|平衡型|策略|精选|优选|成长|价值|equity|hybrid|balanced)"
    public_subtype = (
        f"CASE WHEN regexp_matches({product_descriptor}, '{index_marker}') THEN 'INDEX_ETF_PUBLIC_FUND' "
        f"WHEN regexp_matches({product_descriptor}, '{active_marker}') THEN 'ACTIVE_PUBLIC_FUND' "
        "ELSE 'OTHER_PUBLIC_FUND' END"
    )
    subtype_confidence = (
        f"CASE WHEN regexp_matches({fund_type_descriptor}, '{index_marker}') "
        f"OR regexp_matches({fund_type_descriptor}, '{active_marker}') THEN 'RULE_HIGH' "
        f"WHEN regexp_matches({product_descriptor}, '{index_marker}') "
        f"OR regexp_matches({product_descriptor}, '{active_marker}') THEN 'RULE_MEDIUM' "
        "ELSE 'RULE_MEDIUM' END"
    )
    where_version = ""
    if "schema_version" in columns:
        where_version = f"AND CAST({_identifier(columns['schema_version'])} AS VARCHAR) = { _sql_literal(BASE_SCHEMA_VERSION) }"
    connection.execute(
        f"""
        INSERT INTO staging.v21_public_source
        SELECT {expressions['report_period_end']}, UPPER(TRIM({expressions['stock_code']})), {expressions['stock_name']},
               {expressions['industry_l2_name']}, {expressions['concept_tags']}, {expressions['product_id']},
               {expressions['product_name']}, {expressions['representative_share_code']},
               {expressions['representative_share_name']},
               nullif(trim({expressions['fund_manager']}), ''),
               nullif(trim({expressions['fund_company_namespace']}), ''),
               {expressions['fund_type']}, {public_subtype}, {subtype_confidence},
               {expressions['observed_shares']}, {expressions['observed_market_value']}
        FROM {source}
        WHERE {expressions['report_period_end']} >= DATE {_sql_literal(config.published_period_ends[0].isoformat())}
          AND {expressions['report_period_end']} <= DATE {_sql_literal(config.formal_max_period_end.isoformat())}
          {where_version}
        """
    )
    connection.execute(
        """
        UPDATE staging.v21_public_source AS source
        SET fund_manager = coalesce(source.fund_manager, registry.fund_manager),
            fund_company_namespace = coalesce(
                source.fund_company_namespace,
                registry.fund_company_namespace
            )
        FROM staging.v21_product_registry AS registry
        WHERE registry.product_id = source.product_id
        """
    )
    connection.execute(
        """
        CREATE TABLE staging.v21_public_product AS
        SELECT product_id, max(product_name) AS product_name,
               max(representative_share_code) AS representative_share_code,
               max(representative_share_name) AS representative_share_name,
               max(fund_manager) AS fund_manager,
               max(fund_company_namespace) AS fund_company_namespace,
               coalesce(nullif(max(fund_manager), ''), nullif(max(fund_company_namespace), '')) AS manager_name,
               max(institution_subtype) AS institution_subtype,
               max(subtype_classification_confidence) AS subtype_classification_confidence
        FROM staging.v21_public_source
        GROUP BY product_id
        """
    )
    _create_public_action_source(connection)
    _create_v21_stock_metrics(connection)
    connection.execute(
        """
        INSERT INTO fact.observed_institution_position
        SELECT ?, ?, s.report_period_end, s.stock_code, s.stock_name, s.industry_l2_name, s.concept_tags,
               s.product_id, s.product_id, t.institution_class, s.institution_subtype,
               s.representative_share_code, s.representative_share_name, s.observed_shares, s.observed_market_value,
               NULL, ?, ?, TRUE, 'OBSERVED', ?, 1, NULL,
               COALESCE(a.position_action, 'UNKNOWN'), NULL, a.action_evidence_source,
               CASE WHEN a.position_action IS NULL THEN 'no_complete_v21_transition' END,
               s.subtype_classification_confidence, 'v21_product_authority', 'NOT_REQUIRED', t.is_count_eligible,
               t.is_external_institution, t.is_long_term_capital,
               t.is_active_secondary_market, t.is_employee_internal_capital
        FROM staging.v21_public_source s
        JOIN staging.institution_taxonomy t ON t.institution_subtype = s.institution_subtype
        LEFT JOIN staging.v21_public_action a
          ON a.report_period_end = s.report_period_end AND a.stock_code = s.stock_code AND a.product_id = s.product_id
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, PUBLIC_SCOPE, PUBLIC_SCOPE_FAMILY, PUBLIC_SOURCE_AUTHORITY],
    )



def _create_v21_product_registry(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute(
        """
        CREATE TABLE staging.v21_product_registry (
            product_id VARCHAR NOT NULL,
            fund_company_namespace VARCHAR,
            fund_manager VARCHAR
        )
        """
    )
    if not _relation_exists(connection, "base.core.dim_fund_product"):
        return
    columns = _relation_columns(connection, "base.core.dim_fund_product")
    if "product_id" not in columns:
        return
    filters = [f"nullif(trim({_source_text(columns, 'product_id')}), '') IS NOT NULL"]
    if "schema_version" in columns:
        filters.append(
            f"CAST({_identifier(columns['schema_version'])} AS VARCHAR) = {_sql_literal(BASE_SCHEMA_VERSION)}"
        )
    connection.execute(
        f"""
        INSERT INTO staging.v21_product_registry
        SELECT {_source_text(columns, 'product_id')} AS product_id,
               max(nullif(trim({_source_text(columns, 'fund_company_namespace')}), '')) AS fund_company_namespace,
               max(nullif(trim({_source_text(columns, 'fund_manager')}), '')) AS fund_manager
        FROM base.core.dim_fund_product
        WHERE {' AND '.join(filters)}
        GROUP BY {_source_text(columns, 'product_id')}
        """
    )



def _create_public_action_source(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute(
        """
        CREATE TABLE staging.v21_public_action AS
        SELECT NULL::DATE AS report_period_end, NULL::VARCHAR AS stock_code, NULL::VARCHAR AS product_id,
               NULL::VARCHAR AS position_action, NULL::VARCHAR AS action_evidence_source
        WHERE FALSE
        """
    )
    _append_public_action_source(
        connection,
        relation="base.mart.fact_top10_transition",
        source_name="V21_TOP10_TRANSITION",
        quarter_months=(3, 9),
    )
    _append_public_action_source(
        connection,
        relation="base.mart.fact_full_transition",
        source_name="V21_FULL_TRANSITION",
        quarter_months=(6, 12),
    )



def _append_public_action_source(
    connection: duckdb.DuckDBPyConnection,
    *,
    relation: str,
    source_name: str,
    quarter_months: tuple[int, int],
) -> None:
    if not _relation_exists(connection, relation):
        return
    columns = _relation_columns(connection, relation)
    required = ("report_period_end", "stock_code", "product_id", "action")
    if any(name not in columns for name in required):
        return
    period = _source_date(columns, "report_period_end")
    stock = _source_text(columns, "stock_code")
    product = _source_text(columns, "product_id")
    action = _source_text(columns, "action")
    filters = [f"month({period}) IN ({quarter_months[0]}, {quarter_months[1]})"]
    if "schema_version" in columns:
        filters.append(
            f"CAST({_identifier(columns['schema_version'])} AS VARCHAR) = {_sql_literal(BASE_SCHEMA_VERSION)}"
        )
    order = _identifier(columns["run_id"]) + " DESC" if "run_id" in columns else f"{product} ASC"
    connection.execute(
        f"""
        INSERT INTO staging.v21_public_action
        SELECT report_period_end, stock_code, product_id, position_action, action_evidence_source
        FROM (
            SELECT {period} AS report_period_end, UPPER(TRIM({stock})) AS stock_code,
                   {product} AS product_id,
                   CASE lower({action})
                        WHEN 'new' THEN 'NEW' WHEN 'add' THEN 'ADD' WHEN 'reduce' THEN 'REDUCE'
                        WHEN 'flat' THEN 'FLAT' WHEN 'exit' THEN 'EXIT' ELSE 'UNKNOWN' END AS position_action,
                   {_sql_literal(source_name)} AS action_evidence_source,
                   row_number() OVER (
                       PARTITION BY {period}, UPPER(TRIM({stock})), {product}
                       ORDER BY {order}
                   ) AS source_rank
            FROM {relation}
            WHERE {' AND '.join(filters)}
        ) ranked
        WHERE source_rank = 1
        """
    )



def _create_v21_stock_metrics(connection: duckdb.DuckDBPyConnection) -> None:
    relation = "base.presentation.stock_quadrant"
    if not _relation_exists(connection, relation):
        return
    columns = _relation_columns(connection, relation)
    if "report_period_end" not in columns or "stock_code" not in columns:
        return

    period = _source_date(columns, "report_period_end")
    stock = _source_text(columns, "stock_code")
    values = (
        _source_number(columns, "net_breadth_product", "x_product"),
        _source_number(columns, "x_product", "net_breadth_product"),
        _source_number(columns, "net_observed_capital_flow_qfq"),
        _source_number(columns, "top10_disclosed_shares_pct_circulating_shares"),
        _source_number(columns, "net_breadth_product_qoq_delta"),
        _source_number(columns, "net_breadth_product_yoy_delta"),
        _source_number(columns, "net_observed_capital_flow_qfq_qoq_delta"),
        _source_number(columns, "net_observed_capital_flow_qfq_yoy_delta"),
        _source_number(columns, "top10_disclosed_shares_pct_circulating_shares_qoq_delta"),
        _source_number(columns, "top10_disclosed_shares_pct_circulating_shares_yoy_delta"),
        _source_number(columns, "report_period_return_pct"),
        _source_number(columns, "report_period_yoy_return_pct"),
        _source_number(columns, "announcement_interval_return_pct"),
        _source_date(columns, "report_period_price_trade_date", "price_trade_date"),
        _source_number(columns, "report_period_raw_close", "raw_close"),
        _source_number(columns, "report_period_qfq_close", "qfq_close"),
        _source_date(columns, "report_period_qfq_anchor_date", "qfq_anchor_date"),
        _source_text(columns, "report_period_price_source", "price_source"),
        _source_text(columns, "report_period_price_null_reason", "price_null_reason"),
        _source_text(columns, "price_observation_type"),
        (
            f"TRY_CAST({_identifier(columns['price_is_derived'])} AS BOOLEAN)"
            if "price_is_derived" in columns
            else "NULL::BOOLEAN"
        ),
    )
    filters = []
    if "schema_version" in columns:
        filters.append(
            f"CAST({_identifier(columns['schema_version'])} AS VARCHAR) = {_sql_literal(BASE_SCHEMA_VERSION)}"
        )
    where_sql = "WHERE " + " AND ".join(filters) if filters else ""
    order_sql = _identifier(columns["run_id"]) + " DESC" if "run_id" in columns else f"{stock} ASC"
    connection.execute(
        f"""
        INSERT INTO staging.v21_stock_metrics
        SELECT report_period_end, stock_code, {', '.join(f'metric_{index}' for index in range(len(values)))}
        FROM (
            SELECT {period} AS report_period_end, UPPER(TRIM({stock})) AS stock_code,
                   {', '.join(f'{value} AS metric_{index}' for index, value in enumerate(values))},
                   row_number() OVER (PARTITION BY {period}, UPPER(TRIM({stock})) ORDER BY {order_sql}) AS source_rank
            FROM {relation} {where_sql}
        ) ranked
        WHERE source_rank = 1
        """
    )
