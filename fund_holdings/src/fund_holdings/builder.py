"""DuckDB v2 builder for the Fund Holdings Q1 warehouse."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import is_dataclass, replace
from pathlib import Path
from typing import Any

import duckdb

from .audit import collect_database_checks, run_audit
from .company_tracking import _ENDPOINT_COLUMNS as _COMPANY_TRACKING_SOURCE_COLUMNS
from .f10 import load_f10_excluded_calibration_run_ids, verification_status_case_sql
from .normalization import (
    FULL_DISCLOSURE_PERIODS,
    PUBLISHED_END_PERIOD,
    SCHEMA_VERSION,
    STANDARD_PERIODS,
    assert_normalization_contract_examples,
    company_tracking_dir_path,
    config_value,
    full_disclosure_periods_for,
    legacy_db_path,
    market_cache_path,
    new_run_id,
    normalized_product_name_sql,
    now_utc,
    numeric_config,
    output_db_path,
    release_status_for,
    safe_run_id,
    share_class_priority_sql,
    share_class_sql,
    standard_periods_for,
    supplemental_coverage_path,
    supplemental_snapshot_path,
    sql_dates,
    sql_literal,
)



from .builder_common import (
    BUILDER_VERSION,
    DATA_LAYER_SCHEMA_VERSION,
    SCHEMA_VERSION,
    _COMPANY_EVIDENCE_RELATIONS,
    _CONFIRMED_COVERAGE_STATUSES,
    _FUND_REFERENCE_FIELDS,
    _STOCK_REFERENCE_FIELDS,
    _create_schemas,
    _create_table,
    _period_values,
    _relation_schema,
    _release_exclusion_reason,
    _set_duckdb_limits,
    _source_rank_sql,
)
from .builder_facts import (
    _create_company_evidence,
    _create_directory_market_reference,
    _create_empty_trade_calendar,
    _create_products_and_disclosures,
    _create_stock_period_prices,
)
from .builder_industry import _create_industry_marts
from .builder_marts import _create_marts_and_presentation, _create_stock_marts
from .builder_presentation import _create_presentation
from .builder_publish import (
    _OutputDbAuditConfig,
    _audit_config_for_path,
    _create_indexes,
    _publish_after_audits,
    _run_read_only_release_audits,
    _store_quality_checks,
    _update_manifest,
)
from .builder_quality import _create_quality_metadata
from .builder_snapshot import (
    _create_disclosure_coverage,
    _create_metadata_tables,
    _create_scoped_snapshot,
    _create_source_snapshot,
    _create_supplemental_source_reconciliation,
    _read_only_coverage_relation,
    _read_only_supplemental_relation,
    _supplemental_enrichment_query,
)
from .builder_transitions import _create_full_and_industry_transitions, _create_top10_transitions

# Public API alias (F-05); the underscore name remains as a one-cycle alias.
create_directory_market_reference = _create_directory_market_reference

def build(config: Any, run_id: str | None = None) -> dict:
    """Build a release into a temporary DuckDB file and atomically publish it."""

    assert_normalization_contract_examples()
    legacy_path = legacy_db_path(config)
    market_path = market_cache_path(config)
    target_path = output_db_path(config)
    standard_periods = standard_periods_for(config)
    full_disclosure_periods = full_disclosure_periods_for(config, standard_periods=standard_periods)
    max_period_end = str(config_value(config, "max_period_end", default=standard_periods[-1]))
    if max_period_end != standard_periods[-1]:
        raise ValueError("max_period_end must equal the final standard period")
    max_period_label = str(config_value(config, "max_period_label", default=max_period_end))
    exclusion_reason = _release_exclusion_reason(max_period_label)
    release_status = release_status_for(config)
    supplemental_snapshot = supplemental_snapshot_path(config)
    supplemental_coverage = supplemental_coverage_path(config)
    company_tracking_dir = company_tracking_dir_path(config)
    is_dynamic_release = max_period_end > PUBLISHED_END_PERIOD
    provisional_period = max_period_end if is_dynamic_release and release_status != "INTERIM_COMPLETE" else None
    if is_dynamic_release and supplemental_snapshot is None:
        raise ValueError("A dynamic release requires source.supplemental_snapshot")
    if is_dynamic_release and supplemental_coverage is None:
        raise ValueError("A dynamic release requires source.supplemental_coverage")
    if not legacy_path.exists():
        raise FileNotFoundError(f"legacy_db does not exist: {legacy_path}")
    if not market_path.exists():
        raise FileNotFoundError(f"market_cache does not exist: {market_path}")
    if legacy_path.resolve() == target_path.resolve() or market_path.resolve() == target_path.resolve():
        raise ValueError("output_db must differ from legacy_db and market_cache")

    run_id = safe_run_id(run_id or new_run_id())
    target_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target_path.with_name(f".{target_path.stem}.{run_id}.tmp{target_path.suffix}")
    if temp_path.exists():
        temp_path.unlink()

    tolerance = numeric_config(config, "share_tolerance", 1e-8)
    started_at = now_utc()
    normal_checks: list[dict] = []
    hard_checks: list[dict] = []
    try:
        with duckdb.connect(str(temp_path)) as conn:
            _set_duckdb_limits(conn, config, temp_path)
            conn.execute(f"ATTACH {sql_literal(legacy_path)} AS legacy (READ_ONLY)")
            _create_schemas(conn)
            if market_path.is_dir():
                market_reference = _create_directory_market_reference(
                    conn,
                    market_path=market_path,
                    run_id=run_id,
                )
                market_cache_mode = "complete_csv_directory_with_trade_calendar"
                market_source_name = "market_cache.market_*.csv"
            elif market_path.resolve() == legacy_path.resolve():
                market_reference = "legacy.reference.stock_announcement_market_data"
                market_cache_mode = "legacy_reference_same_database"
                market_source_name = market_reference
                _create_empty_trade_calendar(conn, run_id=run_id)
            else:
                conn.execute(f"ATTACH {sql_literal(market_path)} AS market_cache (READ_ONLY)")
                market_reference = "market_cache.reference.stock_announcement_market_data"
                market_cache_mode = "attached_read_only_database"
                market_source_name = market_reference
                _create_empty_trade_calendar(conn, run_id=run_id)
            _create_metadata_tables(
                conn,
                run_id=run_id,
                started_at=started_at,
                legacy_path=legacy_path,
                market_path=market_path,
                market_cache_mode=market_cache_mode,
                market_source_name=market_source_name,
                target_path=target_path,
                release_status=release_status,
                max_period_end=max_period_end,
                supplemental_snapshot=supplemental_snapshot,
                supplemental_coverage=supplemental_coverage,
            )
            _create_scoped_snapshot(
                conn,
                run_id=run_id,
                standard_periods=standard_periods,
                max_period_label=max_period_label,
                supplemental_snapshot=supplemental_snapshot,
            )
            _create_products_and_disclosures(
                conn,
                run_id=run_id,
                market_reference=market_reference,
                standard_periods=standard_periods,
            )
            if supplemental_coverage is not None:
                _create_disclosure_coverage(
                    conn,
                    supplemental_coverage=supplemental_coverage,
                    max_period_end=max_period_end,
                )
            if supplemental_snapshot is not None:
                _create_supplemental_source_reconciliation(conn)
            _create_quality_metadata(
                conn,
                standard_periods=standard_periods,
                excluded_calibration_run_ids=load_f10_excluded_calibration_run_ids(config),
            )
            _create_top10_transitions(
                conn,
                run_id=run_id,
                tolerance=tolerance,
                standard_periods=standard_periods,
                provisional_period=provisional_period,
            )
            _create_full_and_industry_transitions(
                conn,
                run_id=run_id,
                tolerance=tolerance,
                full_disclosure_periods=full_disclosure_periods,
                provisional_period=provisional_period,
            )
            _create_marts_and_presentation(conn, run_id=run_id)
            if is_dynamic_release:
                _create_company_evidence(
                    conn,
                    company_tracking_dir=company_tracking_dir,
                    report_period=max_period_end,
                    run_id=run_id,
                )
            _create_indexes(conn)
            _update_manifest(
                conn,
                completed_at=now_utc(),
                exclusion_reason=exclusion_reason,
            )
            _store_quality_checks(conn, run_id=run_id, checks=[], audit_level="source_metadata")
            _create_table(conn, "presentation.quality_summary", "SELECT * FROM audit.quality_check")

            normal_checks = collect_database_checks(conn, config, hard=False, require_manifest_passed=False)
            hard_checks = collect_database_checks(conn, config, hard=True, require_manifest_passed=False)
            _store_quality_checks(conn, run_id=run_id, checks=normal_checks, audit_level="normal_prepublication")
            _store_quality_checks(conn, run_id=run_id, checks=hard_checks, audit_level="hard_prepublication")
            failures = [check for check in normal_checks + hard_checks if not check["passed"]]
            if failures:
                failed_names = ", ".join(check["name"] for check in failures)
                raise RuntimeError(f"release gates failed before publication: {failed_names}")
            conn.execute("UPDATE meta.run_manifest SET status = 'PASSED'")
            _store_quality_checks(
                conn,
                run_id=run_id,
                checks=[{"name": "manifest_status", "passed": True, "expected": "PASSED", "observed": "PASSED", "detail": ""}],
                audit_level="publication",
            )
            _create_table(conn, "presentation.quality_summary", "SELECT * FROM audit.quality_check")

        published_normal_audit, published_hard_audit = _publish_after_audits(
            config,
            temp_path,
            target_path,
        )
        return {
            "status": "PASSED",
            "run_id": run_id,
            "schema_version": SCHEMA_VERSION,
            "release_status": release_status,
            "output_db": str(target_path),
            "normal_audit": published_normal_audit,
            "hard_audit": published_hard_audit,
            "file_sha256": published_normal_audit["file_sha256"],
        }
    except Exception:
        if temp_path.exists():
            temp_path.unlink()
        raise
