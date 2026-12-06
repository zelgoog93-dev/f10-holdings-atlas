"""Normalized parquet loading and column-alias helpers (step 8j)."""

from __future__ import annotations

from pathlib import Path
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
from .institution_ddl import COMPANY_FLOAT_SCOPE, COMPANY_FLOAT_SCOPE_FAMILY, COMPANY_TOTAL_SCOPE, COMPANY_TOTAL_SCOPE_FAMILY, VALID_CLASSES, VALID_SUBTYPES

def _normalized_parquets(root: Path) -> tuple[Path, ...]:
    if not root.exists():
        return ()
    if not root.is_dir():
        raise ValueError(f"institution.paths.normalized_dir must be a directory: {root}")
    return tuple(sorted(path.resolve() for path in root.rglob("*") if path.is_file() and path.suffix.lower() in {".parquet", ".pq"}))



def _partition_normalized_sources(
    source_paths: tuple[Path, ...],
) -> tuple[tuple[Path, ...], Path | None, Path | None]:
    quarantine = tuple(path for path in source_paths if path.name.lower() == "institution_holder_quarantine.parquet")
    coverage = tuple(path for path in source_paths if path.name.lower() == "institution_holder_coverage.parquet")
    if len(quarantine) > 1 or len(coverage) > 1:
        raise ValueError("Normalized institution inputs must contain at most one quarantine and one coverage Parquet")
    reserved = {*quarantine, *coverage}
    company = tuple(path for path in source_paths if path not in reserved)
    return company, quarantine[0] if quarantine else None, coverage[0] if coverage else None



def _load_normalized_company_parquet(
    connection: duckdb.DuckDBPyConnection,
    *,
    source_path: Path,
    run_id: str,
    forced_quarantine: bool,
) -> None:
    relation = f"read_parquet({_sql_literal(source_path)})"
    columns = _relation_columns(connection, relation)
    required_groups = {
        "report period": (
            "report_period_end",
            "provider_returned_period",
            "requested_period",
            "end_date",
            "report_period",
            "period",
        ),
        "stock code": ("stock_code", "ts_code"),
        "holder name": ("holder_name_raw", "raw_holder_name", "holder_name"),
        "shares": ("observed_shares", "hold_amount", "shares", "current_shares"),
    }
    missing = [label for label, aliases in required_groups.items() if not _first_column(columns, aliases)]
    if missing:
        raise ValueError(f"Normalized company Parquet {source_path} is missing required columns: {', '.join(missing)}")

    def text(*aliases: str) -> str:
        return _source_text(columns, *_first_alias(columns, aliases)) if _first_column(columns, aliases) else "NULL::VARCHAR"

    def number(*aliases: str) -> str:
        return _source_number(columns, *_first_alias(columns, aliases)) if _first_column(columns, aliases) else "NULL::DOUBLE"

    def dated(*aliases: str) -> str:
        return _source_date(columns, *_first_alias(columns, aliases)) if _first_column(columns, aliases) else "NULL::DATE"

    def boolean(default: bool, *aliases: str) -> str:
        if not _first_column(columns, aliases):
            return "TRUE" if default else "FALSE"
        value = text(*aliases)
        return f"COALESCE(TRY_CAST({value} AS BOOLEAN), {'TRUE' if default else 'FALSE'})"

    source_endpoint = text("source_endpoint", "endpoint", "source_name", "source")
    endpoint_sql = f"coalesce(nullif(trim({source_endpoint}), ''), {_sql_literal(source_path.stem)})"
    raw_scope = text("disclosure_scope")
    is_float_scope = (
        f"lower({endpoint_sql}) LIKE '%float%' OR upper(coalesce({raw_scope}, '')) LIKE '%FLOAT%'"
    )
    scope_sql = f"CASE WHEN {is_float_scope} THEN '{COMPANY_FLOAT_SCOPE}' ELSE '{COMPANY_TOTAL_SCOPE}' END"
    scope_family_sql = (
        f"CASE WHEN {is_float_scope} THEN '{COMPANY_FLOAT_SCOPE_FAMILY}' "
        f"ELSE '{COMPANY_TOTAL_SCOPE_FAMILY}' END"
    )
    raw_class = text("institution_class", "holder_class", "top_level_class", "classification")
    class_sql = (
        "CASE WHEN upper(trim(coalesce(" + raw_class + ", 'UNCLASSIFIED'))) IN ("
        + ", ".join(_sql_literal(value) for value in sorted(VALID_CLASSES))
        + ") THEN upper(trim(coalesce(" + raw_class + ", 'UNCLASSIFIED'))) ELSE 'UNCLASSIFIED' END"
    )
    raw_subtype = text("institution_subtype", "holder_subtype", "subtype")
    subtype_sql = (
        "CASE WHEN upper(trim(coalesce(" + raw_subtype + ", 'UNKNOWN'))) IN ("
        + ", ".join(_sql_literal(value) for value in sorted(VALID_SUBTYPES))
        + ") THEN upper(trim(coalesce(" + raw_subtype + ", 'UNKNOWN'))) ELSE 'UNKNOWN' END"
    )
    fallback_row_id = _sql_literal(source_path.name) + " || '#' || CAST(row_number() OVER () AS VARCHAR)"
    vehicle_id = text("vehicle_id", "official_vehicle_id", "official_product_id")
    public_product_id = text("public_fund_product_id", "product_id", "official_product_id")
    requested_period = dated("requested_period", "request_period_end", "request_period", "report_period_end")
    provider_period = dated(
        "provider_returned_period",
        "provider_returned_period_end",
        "provider_period_end",
        "report_period_end",
        "end_date",
    )
    report_period = dated(
        "report_period_end",
        "provider_returned_period",
        "provider_returned_period_end",
        "requested_period",
        "end_date",
        "report_period",
        "period",
    )
    if _first_column(columns, ("request_period_matched", "period_matched")):
        request_period_matched = boolean(False, "request_period_matched", "period_matched")
    else:
        request_period_matched = (
            f"coalesce({requested_period} IS NOT NULL AND {provider_period} IS NOT NULL "
            f"AND {requested_period} = {provider_period}, FALSE)"
        )
    generic_ratio = number("reported_ownership_ratio", "ownership_ratio")
    total_ratio = number("hold_ratio", "reported_total_ownership_ratio")
    float_ratio = number("hold_float_ratio", "reported_float_ownership_ratio")
    ratio_sql = (
        f"CASE WHEN {is_float_scope} THEN coalesce({float_ratio}, {generic_ratio}) "
        f"ELSE coalesce({total_ratio}, {generic_ratio}) END"
    )
    generic_denominator = text("ratio_denominator_definition", "ratio_denominator")
    total_denominator = text("hold_ratio_denominator")
    float_denominator = text("hold_float_ratio_denominator")
    denominator_sql = (
        f"CASE WHEN {is_float_scope} THEN coalesce({float_denominator}, {generic_denominator}, 'FLOATING_SHARE_CAPITAL') "
        f"ELSE coalesce({total_denominator}, {generic_denominator}, 'TOTAL_SHARE_CAPITAL') END"
    )
    connection.execute(
        f"""
        INSERT INTO staging.company_normalized
        SELECT ?, {_sql_literal(str(source_path))}, {report_period},
               upper(trim({text('stock_code', 'ts_code')})), {text('stock_name', 'name')},
               {text('holder_name_raw', 'raw_holder_name', 'holder_name')},
               {text('holder_name_normalized', 'normalized_holder_name', 'holder_name_normalized')},
               {text('holder_type_raw', 'holder_type')}, {endpoint_sql}, {scope_sql}, {scope_family_sql},
               {requested_period}, {provider_period}, {dated('announcement_date', 'ann_date')},
               {text('announcement_version_key', 'announcement_version', 'announcement_version_raw', 'ann_version')},
               coalesce({text('source_row_id', 'row_id')}, {fallback_row_id}),
               {text('source_page_path', 'source_page_id', 'page_id')},
               {text('source_page_response_sha256', 'source_page_response_hash')},
               {text('source_page_file_sha256', 'source_page_file_hash')},
               {text('hold_amount_original_unit', 'original_unit', 'unit')},
               {number('observed_shares', 'hold_amount', 'shares', 'current_shares')},
               {number('observed_market_value', 'market_value', 'hold_market_value')}, {ratio_sql},
               {denominator_sql}, {boolean(False, 'pagination_complete')}, {request_period_matched},
               {boolean(False, 'latest_valid', 'is_latest_valid')},
               coalesce(upper(trim({text('unit_status')})), 'UNKNOWN'), coalesce(upper(trim({text('denominator_status', 'ratio_denominator_status')})), 'UNKNOWN'),
               {vehicle_id}, {text('entity_id', 'beneficial_owner_id')}, {public_product_id},
               {text('account_id', 'holder_account_id')}, {boolean(False, 'accounts_disjoint', 'account_disjoint')},
               {text('manager_id')}, {text('manager_name', 'manager')},
               {class_sql}, {subtype_sql},
               coalesce(upper(trim({text('classification_confidence')})), 'UNCLASSIFIED'),
               coalesce({text('classifier_rule_version')}, 'normalized_input'),
               coalesce(upper(trim({text('manual_review_status')})), 'PENDING'),
               {text('industry_l2_name')}, {text('concept_tags')},
               {'TRUE' if forced_quarantine else 'FALSE'}, {text('quarantine_reason')}
        FROM {relation}
        """,
        [run_id],
    )



def _load_normalization_coverage(
    connection: duckdb.DuckDBPyConnection,
    *,
    source_path: Path,
    run_id: str,
) -> None:
    relation = f"read_parquet({_sql_literal(source_path)})"
    columns = _relation_columns(connection, relation)
    required = (
        "source_endpoint",
        "disclosure_scope",
        "disclosure_scope_family",
        "stock_code",
        "requested_period",
        "provider_returned_period",
        "status",
        "pagination_complete",
        "request_period_matched",
        "latest_valid",
        "unit_status",
        "denominator_status",
        "row_count",
        "ledger_path",
        "ledger_sha256",
    )
    missing = [name for name in required if name not in columns]
    if missing:
        raise ValueError(
            f"Normalization coverage Parquet {source_path} is missing required columns: {', '.join(missing)}"
        )

    endpoint = _source_text(columns, "source_endpoint")
    raw_scope = _source_text(columns, "disclosure_scope")
    is_float_scope = f"lower({endpoint}) LIKE '%float%' OR upper(coalesce({raw_scope}, '')) LIKE '%FLOAT%'"
    scope = f"CASE WHEN {is_float_scope} THEN '{COMPANY_FLOAT_SCOPE}' ELSE '{COMPANY_TOTAL_SCOPE}' END"
    family = (
        f"CASE WHEN {is_float_scope} THEN '{COMPANY_FLOAT_SCOPE_FAMILY}' "
        f"ELSE '{COMPANY_TOTAL_SCOPE_FAMILY}' END"
    )
    connection.execute(
        f"""
        INSERT INTO staging.institution_holder_coverage
        SELECT ?, {_sql_literal(str(source_path))}, trim({endpoint}), {scope}, {family},
               upper(trim({_source_text(columns, 'stock_code')})), {_source_date(columns, 'requested_period')},
               {_source_date(columns, 'provider_returned_period')}, upper(trim({_source_text(columns, 'status')})),
               TRY_CAST({_identifier(columns['pagination_complete'])} AS BOOLEAN),
               TRY_CAST({_identifier(columns['request_period_matched'])} AS BOOLEAN),
               TRY_CAST({_identifier(columns['latest_valid'])} AS BOOLEAN),
               upper(trim({_source_text(columns, 'unit_status')})),
               upper(trim({_source_text(columns, 'denominator_status')})),
               TRY_CAST({_identifier(columns['row_count'])} AS BIGINT),
               {_source_text(columns, 'ledger_path')}, lower({_source_text(columns, 'ledger_sha256')})
        FROM {relation}
        """,
        [run_id],
    )



def _relation_columns(connection: duckdb.DuckDBPyConnection, relation: str) -> dict[str, str]:
    try:
        return _db_relation_columns(connection, relation, raw=True)
    except duckdb.Error as exc:
        raise ValueError(f"Required relation is unavailable: {relation}") from exc



def _require_relation_columns(connection: duckdb.DuckDBPyConnection, relation: str, required: Iterable[str]) -> None:
    columns = _relation_columns(connection, relation)
    missing = [name for name in required if name not in columns]
    if missing:
        raise ValueError(f"{relation} is missing V2.1 authority columns: {', '.join(missing)}")



def _source_text(columns: dict[str, str], *aliases: str) -> str:
    name = _first_column(columns, aliases)
    return f"CAST({_identifier(name)} AS VARCHAR)" if name else "NULL::VARCHAR"



def _source_number(columns: dict[str, str], *aliases: str) -> str:
    name = _first_column(columns, aliases)
    return f"TRY_CAST({_identifier(name)} AS DOUBLE)" if name else "NULL::DOUBLE"



def _source_date(columns: dict[str, str], *aliases: str) -> str:
    name = _first_column(columns, aliases)
    if not name:
        return "NULL::DATE"
    value = f"CAST({_identifier(name)} AS VARCHAR)"
    return f"COALESCE(TRY_CAST({value} AS DATE), TRY_STRPTIME({value}, '%Y%m%d')::DATE)"



def _first_column(columns: dict[str, str], aliases: Iterable[str]) -> str | None:
    return next((columns[alias.lower()] for alias in aliases if alias.lower() in columns), None)



def _first_alias(columns: dict[str, str], aliases: Iterable[str]) -> tuple[str, ...]:
    name = _first_column(columns, aliases)
    return (name,) if name is not None else ()



def _sql_list(values: Iterable[str]) -> str:
    return ", ".join(_sql_literal(value) for value in sorted(values))
