"""Read-only release audit for the additive Institution V2.2 sidecar.

The audit deliberately evaluates the sidecar as a released research artifact.
It never repairs data, changes release metadata, or opens either DuckDB file for
writing.  A failed check is evidence, not an invitation to infer a zero holding.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import duckdb

from .institution_config import (
    BASE_SCHEMA_VERSION,
    INSTITUTION_SCHEMA_VERSION,
    InstitutionConfig,
    load_institution_config,
    verify_base_sha256,
)


class InstitutionReleaseAuditError(RuntimeError):
    """Raised when a caller requires a passed Institution V2.2 release."""


_REQUIRED_RELATIONS = (
    "meta.institution_schema_version",
    "meta.institution_run_manifest",
    "meta.base_warehouse_reference",
    "dim.institution_entity",
    "dim.investment_vehicle",
    "bridge.vehicle_party_role",
    "fact.holder_disclosure_observation",
    "fact.observed_institution_position",
    "fact.institution_scope_event",
    "quality.institution_classification_queue",
    "mart.stock_institution_period",
    "mart.institution_stock_period",
    "mart.institution_class_period",
    "presentation.institution_quadrant",
    "presentation.stock_institution_timeline",
    "presentation.institution_reverse_lookup",
    "presentation.institution_quality_summary",
    "staging.v21_public_source",
    "staging.institution_holder_coverage",
)

_REQUIRED_QUADRANT_COLUMNS = frozenset(
    {
        "run_id",
        "institution_schema_version",
        "report_period_end",
        "stock_code",
        "stock_name",
        "disclosure_scope_family",
        "institution_class",
        "vehicle_count",
        "manager_count",
        "add_vehicle_count",
        "reduce_vehicle_count",
        "entered_scope_vehicle_count",
        "exited_scope_vehicle_count",
        "net_breadth",
        "observed_net_capital_change",
        "ownership_float_ratio",
        "classification_quality",
        "completeness_scope",
    }
)

_FORMAL_PERIOD_RELATIONS = (
    "fact.observed_institution_position",
    "fact.institution_scope_event",
    "mart.stock_institution_period",
    "mart.institution_stock_period",
    "mart.institution_industry_period",
    "mart.institution_class_period",
    "presentation.institution_quadrant",
    "presentation.stock_institution_timeline",
    "presentation.institution_reverse_lookup",
)

_ALLOWED_COVERAGE_STATUSES = frozenset(
    {
        "COMPLETE",
        "EMPTY_PROVIDER_RESPONSE",
        "PERIOD_NOT_RETURNED",
        "INDETERMINATE_EMPTY_PROVIDER_RESPONSE",
        "FAILED",
        "PARTITION_FAILED",
        "MISSING_LEDGER",
    }
)
_COMPANY_SCOPE_FAMILIES = frozenset({"COMPANY_TOP10_TOTAL", "COMPANY_TOP10_FLOAT"})
_AUDIT_CONTRACT_VERSION = "2"
_REPORT_FILES = ("机构持仓V2.2发布报告.md", "机构持仓V2.2发布报告.html")
_EXPORT_FILES = (
    "机构持仓V2.2个股机构明细.csv",
    "机构持仓V2.2个股机构明细.parquet",
    "机构持仓V2.2机构分类汇总.csv",
    "机构持仓V2.2数据质量.csv",
)


def audit_institution_release(
    config: InstitutionConfig | str | Path,
    *,
    hard: bool = False,
    write_manifest: bool = False,
) -> dict[str, Any]:
    """Audit a sidecar release and return JSON-serializable evidence.

    ``write_manifest`` is intentionally opt-in.  When requested, the only
    write is an atomic JSON evidence file under ``config.runtime_dir``.
    """

    resolved = _as_config(config)
    started_at = _utc_now()
    checks: list[dict[str, Any]] = []
    relation_counts: dict[str, int] = {}
    metadata: dict[str, Any] | None = None

    if not resolved.output_db.is_file():
        _append_check(
            checks,
            "sidecar_exists",
            False,
            "positive",
            {"path": str(resolved.output_db), "reason": "sidecar file does not exist"},
        )
        return _finalize(
            resolved,
            checks,
            relation_counts,
            hard=hard,
            started_at=started_at,
            write_manifest=write_manifest,
            artifact_hashes=_release_artifact_hashes(resolved),
        )

    with duckdb.connect(str(resolved.output_db), read_only=True) as connection:
        _audit_required_relations(connection, checks, relation_counts)
        if not _all_passed(checks):
            return _finalize(
                resolved,
                checks,
                relation_counts,
                hard=hard,
                started_at=started_at,
                write_manifest=write_manifest,
            )

        metadata = _release_metadata(connection)
        _audit_metadata(connection, resolved, metadata, checks)
        _audit_period_boundary(connection, resolved, checks)
        _audit_canonical_keys(connection, checks)
        _audit_coverage_semantics(connection, checks)
        _audit_public_fund_authority(connection, checks)
        _audit_manager_vehicle_identity(connection, checks)
        _audit_class_rollups(connection, checks)
        _audit_contract_fields(connection, checks)
        _audit_adversarial_guards(connection, checks)
        if hard:
            _audit_hard_guards(connection, resolved, checks, relation_counts)

    _audit_base_hash(resolved, metadata, checks)
    artifact_hashes = _release_artifact_hashes(resolved)
    run_id = _passed_run_id(metadata)
    _append_check(
        checks,
        "release_artifact_hashes_captured",
        True,
        "positive",
        {
            "contract_version": _AUDIT_CONTRACT_VERSION,
            "aggregate_sha256": artifact_hashes["aggregate_sha256"],
            "normalized_company_inputs_state": artifact_hashes["normalized_company_inputs"]["state"],
        },
    )
    if hard:
        _audit_normal_manifest_contract(resolved, run_id, artifact_hashes, checks)
    return _finalize(
        resolved,
        checks,
        relation_counts,
        hard=hard,
        started_at=started_at,
        write_manifest=write_manifest,
        run_id=run_id,
        artifact_hashes=artifact_hashes,
    )


def require_passed_institution_release(
    config: InstitutionConfig | str | Path,
    *,
    hard: bool = False,
) -> dict[str, Any]:
    """Return the audit manifest or fail closed before publication."""

    result = audit_institution_release(config, hard=hard)
    if result["status"] != "PASSED":
        failures = ", ".join(item["id"] for item in result["checks"] if not item["passed"])
        raise InstitutionReleaseAuditError(f"Institution V2.2 release audit failed: {failures}")
    return result


_as_config = InstitutionConfig.from_any  # 8b: centralized in institution_config


def _audit_required_relations(
    connection: duckdb.DuckDBPyConnection,
    checks: list[dict[str, Any]],
    relation_counts: dict[str, int],
) -> None:
    missing = [relation for relation in _REQUIRED_RELATIONS if not _relation_exists(connection, relation)]
    _append_check(
        checks,
        "required_relations",
        not missing,
        "positive",
        {"missing": missing, "required": list(_REQUIRED_RELATIONS)},
    )
    if missing:
        return
    for relation in _REQUIRED_RELATIONS:
        relation_counts[relation] = int(connection.execute(f"SELECT count(*) FROM {_identifier(relation)}").fetchone()[0])


def _release_metadata(connection: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    schema_rows = _rows(
        connection,
        "SELECT run_id, institution_schema_version, base_schema_version FROM meta.institution_schema_version",
    )
    manifests = _rows(
        connection,
        """
        SELECT run_id, institution_schema_version, base_schema_version, status, release_status,
               base_sha256, base_db_path, output_db_path, normalized_parquet_count
        FROM meta.institution_run_manifest
        """,
    )
    references = _rows(
        connection,
        """
        SELECT run_id, institution_schema_version, base_schema_version, base_sha256, base_db_path,
               base_manifest_status
        FROM meta.base_warehouse_reference
        """,
    )
    return {"schema_rows": schema_rows, "manifests": manifests, "references": references}


def _audit_metadata(
    connection: duckdb.DuckDBPyConnection,
    config: InstitutionConfig,
    metadata: dict[str, Any],
    checks: list[dict[str, Any]],
) -> None:
    schemas = metadata["schema_rows"]
    manifests = metadata["manifests"]
    references = metadata["references"]
    passed_manifests = [row for row in manifests if row["status"] == "PASSED"]
    passed = len(schemas) == 1 and len(passed_manifests) == 1 and len(references) == 1
    detail: dict[str, Any] = {
        "schema_rows": schemas,
        "manifest_count": len(manifests),
        "passed_manifest_count": len(passed_manifests),
        "reference_count": len(references),
    }
    if passed:
        schema = schemas[0]
        manifest = passed_manifests[0]
        reference = references[0]
        passed = (
            schema["run_id"] == manifest["run_id"] == reference["run_id"]
            and schema["institution_schema_version"] == manifest["institution_schema_version"] == reference["institution_schema_version"] == INSTITUTION_SCHEMA_VERSION
            and schema["base_schema_version"] == manifest["base_schema_version"] == reference["base_schema_version"] == BASE_SCHEMA_VERSION
            and manifest["base_sha256"] == reference["base_sha256"]
            and manifest["base_db_path"] == reference["base_db_path"]
            and Path(str(manifest["output_db_path"])).name == config.output_db.name
        )
        detail["run_id"] = manifest["run_id"]
        detail["release_status"] = manifest["release_status"]
    _append_check(checks, "release_metadata", passed, "positive", detail)


def _audit_base_hash(config: InstitutionConfig, metadata: dict[str, Any], checks: list[dict[str, Any]]) -> None:
    try:
        actual_hash = verify_base_sha256(config)
    except Exception as exc:
        _append_check(
            checks,
            "base_warehouse_hash",
            False,
            "positive",
            {"reason": str(exc)},
        )
        return
    references = metadata["references"]
    manifest = next((row for row in metadata["manifests"] if row["status"] == "PASSED"), None)
    recorded = references[0]["base_sha256"] if len(references) == 1 else None
    passed = actual_hash == config.base_sha256 == recorded and manifest is not None and manifest["base_sha256"] == actual_hash
    _append_check(
        checks,
        "base_warehouse_hash",
        passed,
        "positive",
        {"actual": actual_hash, "recorded": recorded, "configured": config.base_sha256},
    )


def _audit_period_boundary(
    connection: duckdb.DuckDBPyConnection,
    config: InstitutionConfig,
    checks: list[dict[str, Any]],
) -> None:
    allowed = set(config.published_period_ends)
    violations: list[dict[str, Any]] = []
    for relation in _FORMAL_PERIOD_RELATIONS:
        if not _relation_exists(connection, relation):
            continue
        rows = _rows(
            connection,
            f"SELECT DISTINCT report_period_end FROM {_identifier(relation)} WHERE report_period_end IS NOT NULL",
        )
        invalid = [str(row["report_period_end"]) for row in rows if _as_date(row["report_period_end"]) not in allowed]
        if invalid:
            violations.append({"relation": relation, "periods": invalid})
    _append_check(
        checks,
        "formal_period_boundary_and_q2_exclusion",
        not violations,
        "positive",
        {
            "formal_min_period_end": config.published_period_ends[0].isoformat(),
            "formal_max_period_end": config.formal_max_period_end.isoformat(),
            "q2_included": False,
            "violations": violations,
        },
    )


def _audit_canonical_keys(connection: duckdb.DuckDBPyConnection, checks: list[dict[str, Any]]) -> None:
    duplicate_positions = int(
        connection.execute(
            """
            SELECT count(*) FROM (
                SELECT report_period_end, stock_code, vehicle_id, count(*) AS n
                FROM fact.observed_institution_position
                GROUP BY 1, 2, 3 HAVING n > 1
            )
            """
        ).fetchone()[0]
    )
    duplicate_scope_events = int(
        connection.execute(
            """
            SELECT count(*) FROM (
                SELECT scope_event_id, count(*) AS n FROM fact.institution_scope_event
                GROUP BY 1 HAVING n > 1
            )
            """
        ).fetchone()[0]
    )
    _append_check(
        checks,
        "canonical_unique_keys",
        duplicate_positions == 0 and duplicate_scope_events == 0,
        "positive",
        {"duplicate_position_keys": duplicate_positions, "duplicate_scope_event_ids": duplicate_scope_events},
    )


def _audit_coverage_semantics(connection: duckdb.DuckDBPyConnection, checks: list[dict[str, Any]]) -> None:
    unknown_statuses = _rows(
        connection,
        """
        SELECT DISTINCT status FROM staging.institution_holder_coverage
        WHERE status IS NULL OR status NOT IN (SELECT * FROM unnest(?))
        """,
        [list(_ALLOWED_COVERAGE_STATUSES)],
    )
    invalid_company_positions = int(
        connection.execute(
            """
            SELECT count(*)
            FROM fact.observed_institution_position p
            JOIN fact.holder_disclosure_observation o
              ON o.holder_observation_id = p.primary_holder_observation_id
            WHERE p.source_authority = 'COMPANY_HOLDER_OBSERVATION'
              AND NOT EXISTS (
                  SELECT 1 FROM staging.institution_holder_coverage c
                  WHERE c.stock_code = p.stock_code
                    AND c.source_endpoint = o.source_endpoint
                    AND c.disclosure_scope_family = p.disclosure_scope_family
                    AND c.requested_period = p.report_period_end
                    AND c.status = 'COMPLETE'
                    AND coalesce(c.pagination_complete, FALSE)
                    AND coalesce(c.request_period_matched, FALSE)
                    AND coalesce(c.latest_valid, FALSE)
                    AND coalesce(c.unit_status, '') = 'CLEAR'
                    AND coalesce(c.denominator_status, '') = 'CLEAR'
              )
            """
        ).fetchone()[0]
    )
    invalid_scope_events = int(
        connection.execute(
            """
            SELECT count(*) FROM fact.institution_scope_event
            WHERE (scope_event = 'SCOPE_NOT_COMPARABLE' AND scope_comparable)
               OR (scope_event <> 'SCOPE_NOT_COMPARABLE' AND NOT scope_comparable)
               OR scope_event NOT IN ('ENTERED_TOP10', 'CONTINUED_TOP10', 'EXITED_TOP10', 'SCOPE_NOT_COMPARABLE')
               OR disclosure_scope_family NOT IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')
            """
        ).fetchone()[0]
    )
    _append_check(
        checks,
        "coverage_completeness_and_status_semantics",
        not unknown_statuses and invalid_company_positions == 0 and invalid_scope_events == 0,
        "positive",
        {
            "unknown_statuses": [row["status"] for row in unknown_statuses],
            "company_positions_without_complete_coverage": invalid_company_positions,
            "invalid_scope_events": invalid_scope_events,
        },
    )


def _audit_public_fund_authority(connection: duckdb.DuckDBPyConnection, checks: list[dict[str, Any]]) -> None:
    invalid_ids = int(
        connection.execute(
            """
            SELECT count(*) FROM fact.observed_institution_position
            WHERE source_authority = 'V21_PRODUCT_DISCLOSURE'
              AND (vehicle_id LIKE 'PUBLIC_FUND:%' OR entity_id <> vehicle_id)
            """
        ).fetchone()[0]
    )
    unreconciled = int(
        connection.execute(
            """
            SELECT count(*) FROM (
                SELECT coalesce(s.report_period_end, p.report_period_end) AS report_period_end,
                       coalesce(s.stock_code, p.stock_code) AS stock_code,
                       coalesce(s.product_id, p.vehicle_id) AS product_id
                FROM staging.v21_public_source s
                FULL OUTER JOIN (
                    SELECT * FROM fact.observed_institution_position
                    WHERE source_authority = 'V21_PRODUCT_DISCLOSURE'
                ) p ON p.report_period_end = s.report_period_end
                   AND p.stock_code = s.stock_code
                   AND p.vehicle_id = s.product_id
                WHERE p.vehicle_id IS NULL OR s.product_id IS NULL
                   OR p.entity_id <> s.product_id
                   OR p.observed_shares IS DISTINCT FROM s.observed_shares
                   OR p.observed_market_value IS DISTINCT FROM s.observed_market_value
                   OR p.representative_share_code IS DISTINCT FROM s.representative_share_code
            )
            """
        ).fetchone()[0]
    )
    company_public_positions = int(
        connection.execute(
            """
            SELECT count(*) FROM fact.observed_institution_position
            WHERE source_authority = 'COMPANY_HOLDER_OBSERVATION' AND institution_class = 'PUBLIC_FUND'
            """
        ).fetchone()[0]
    )
    _append_check(
        checks,
        "public_fund_exact_v21_product_authority",
        invalid_ids == 0 and unreconciled == 0 and company_public_positions == 0,
        "positive",
        {
            "prefixed_or_nonexact_ids": invalid_ids,
            "unreconciled_public_positions": unreconciled,
            "company_public_positions": company_public_positions,
        },
    )


def _audit_manager_vehicle_identity(connection: duckdb.DuckDBPyConnection, checks: list[dict[str, Any]]) -> None:
    duplicate_entities = int(
        connection.execute(
            """
            SELECT count(*) FROM (
                SELECT run_id, entity_id, count(*) AS n FROM dim.institution_entity
                GROUP BY 1, 2 HAVING n <> 1
            )
            """
        ).fetchone()[0]
    )
    collapsed_managers = int(
        connection.execute(
            """
            SELECT count(*) FROM bridge.vehicle_party_role
            WHERE party_role = 'MANAGER' AND party_entity_id = vehicle_id
            """
        ).fetchone()[0]
    )
    dangling_managers = int(
        connection.execute(
            """
            SELECT count(*) FROM bridge.vehicle_party_role r
            LEFT JOIN dim.institution_entity e
              ON e.run_id = r.run_id AND e.entity_id = r.party_entity_id
            WHERE r.party_role = 'MANAGER' AND e.entity_id IS NULL
            """
        ).fetchone()[0]
    )
    _append_check(
        checks,
        "manager_vehicle_identity_separation",
        duplicate_entities == 0 and collapsed_managers == 0 and dangling_managers == 0,
        "positive",
        {
            "duplicate_entity_ids": duplicate_entities,
            "manager_equals_vehicle": collapsed_managers,
            "dangling_manager_entities": dangling_managers,
        },
    )


def _audit_class_rollups(connection: duckdb.DuckDBPyConnection, checks: list[dict[str, Any]]) -> None:
    mismatches = int(
        connection.execute(
            """
            WITH actual AS (
                SELECT p.run_id, p.institution_schema_version, p.report_period_end,
                       p.disclosure_scope_family, p.institution_class,
                       CASE WHEN p.disclosure_scope_family = 'PUBLIC_FUND'
                            THEN 'PUBLIC_FUND_DISCLOSURE'
                            WHEN p.disclosure_scope_family = 'COMPANY_TOP10_TOTAL'
                            THEN 'LOWER_BOUND_COMPANY_TOP10_TOTAL'
                            ELSE 'LOWER_BOUND_COMPANY_TOP10_FLOAT' END AS completeness_scope,
                       sum(p.observed_shares) AS observed_shares,
                       sum(p.observed_market_value) AS observed_market_value,
                       count(DISTINCT p.vehicle_id) FILTER (WHERE p.is_count_eligible) AS vehicle_count,
                       count(DISTINCT r.party_entity_id) FILTER (WHERE p.is_count_eligible) AS manager_count
                FROM fact.observed_institution_position p
                LEFT JOIN bridge.vehicle_party_role r
                  ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id AND r.party_role = 'MANAGER'
                 AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
                 AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
                GROUP BY 1, 2, 3, 4, 5, 6
            )
            SELECT count(*) FROM (
                SELECT coalesce(a.run_id, m.run_id) AS run_id
                FROM actual a FULL OUTER JOIN mart.institution_class_period m
                  ON m.run_id = a.run_id AND m.institution_schema_version = a.institution_schema_version
                 AND m.report_period_end = a.report_period_end
                 AND m.disclosure_scope_family = a.disclosure_scope_family
                 AND m.institution_class = a.institution_class
                 AND m.completeness_scope = a.completeness_scope
                WHERE m.run_id IS NULL OR a.run_id IS NULL
                   OR abs(coalesce(m.observed_shares, 0) - coalesce(a.observed_shares, 0)) > 0.000001
                   OR abs(coalesce(m.observed_market_value, 0) - coalesce(a.observed_market_value, 0))
                        > greatest(1.0, abs(coalesce(a.observed_market_value, 0)) * 0.000000000001)
                   OR m.vehicle_count IS DISTINCT FROM a.vehicle_count
                   OR m.manager_count IS DISTINCT FROM a.manager_count
            )
            """
        ).fetchone()[0]
    )
    _append_check(
        checks,
        "class_rollups_reconcile_to_canonical_positions",
        mismatches == 0,
        "positive",
        {"mismatched_class_rollups": mismatches},
    )


def _audit_contract_fields(connection: duckdb.DuckDBPyConnection, checks: list[dict[str, Any]]) -> None:
    present = _relation_columns(connection, "presentation.institution_quadrant")
    missing = sorted(_REQUIRED_QUADRANT_COLUMNS.difference(present))
    chinese_labels = {
        "vehicle_count": "产品或组合数",
        "manager_count": "管理人数",
        "observed_market_value": "观察持仓市值",
        "disclosure_scope_family": "披露范围家族",
        "completeness_scope": "完整性标签",
        "classification_quality": "分类质量",
    }
    _append_check(
        checks,
        "presentation_and_chinese_api_contract_fields",
        not missing,
        "positive",
        {"missing_columns": missing, "chinese_labels": chinese_labels},
    )


def _audit_adversarial_guards(connection: duckdb.DuckDBPyConnection, checks: list[dict[str, Any]]) -> None:
    company_economic_actions = int(
        connection.execute(
            """
            SELECT count(*) FROM fact.observed_institution_position
            WHERE source_authority = 'COMPANY_HOLDER_OBSERVATION'
              AND (position_action <> 'UNKNOWN' OR observed_capital_flow IS NOT NULL)
            """
        ).fetchone()[0]
    )
    crossed_scope_families = int(
        connection.execute(
            """
            SELECT count(*) FROM fact.institution_scope_event
            WHERE disclosure_scope_family NOT IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')
            """
        ).fetchone()[0]
    )
    quarantined_or_unclassified = int(
        connection.execute(
            """
            SELECT count(*) FROM fact.observed_institution_position
            WHERE institution_class IN ('UNCLASSIFIED', 'NOMINEE_CHANNEL')
               OR manual_review_status = 'UNRESOLVED'
            """
        ).fetchone()[0]
    )
    employee_external = int(
        connection.execute(
            """
            SELECT count(*) FROM fact.observed_institution_position
            WHERE institution_class = 'EMPLOYEE_INTERNAL'
              AND (is_external_institution OR is_active_secondary_market)
            """
        ).fetchone()[0]
    )
    legacy_relations = _rows(
        connection,
        """
        SELECT table_schema || '.' || table_name AS relation
        FROM information_schema.tables
        WHERE lower(table_name) IN ('fact_fund_position_change', 'fund_position_trend', 'position_change_event')
        """,
    )
    passed = (
        company_economic_actions == 0
        and crossed_scope_families == 0
        and quarantined_or_unclassified == 0
        and employee_external == 0
        and not legacy_relations
    )
    _append_check(
        checks,
        "adversarial_scope_identity_and_legacy_guards",
        passed,
        "adversarial",
        {
            "company_scope_rows_with_economic_action_or_flow": company_economic_actions,
            "crossed_total_float_scope_rows": crossed_scope_families,
            "quarantined_or_unclassified_authoritative_rows": quarantined_or_unclassified,
            "employee_internal_external_rows": employee_external,
            "legacy_relations": [row["relation"] for row in legacy_relations],
        },
    )


def _audit_hard_guards(
    connection: duckdb.DuckDBPyConnection,
    config: InstitutionConfig,
    checks: list[dict[str, Any]],
    relation_counts: dict[str, int],
) -> None:
    source_duplicates = int(
        connection.execute(
            """
            SELECT count(*) FROM (
                SELECT holder_observation_id, count(*) AS n
                FROM fact.holder_disclosure_observation GROUP BY 1 HAVING n > 1
            )
            """
        ).fetchone()[0]
    )
    impossible_scope_actions = int(
        connection.execute(
            """
            SELECT count(*) FROM fact.institution_scope_event e
            LEFT JOIN fact.observed_institution_position p
              ON p.run_id = e.run_id AND p.report_period_end = e.report_period_end
             AND p.stock_code = e.stock_code AND p.vehicle_id = e.vehicle_id
             AND p.source_authority = 'COMPANY_HOLDER_OBSERVATION'
            WHERE e.scope_event IN ('ENTERED_TOP10', 'EXITED_TOP10')
              AND p.position_action = 'EXIT'
            """
        ).fetchone()[0]
    )
    queue_leak = int(
        connection.execute(
            """
            SELECT count(*) FROM quality.institution_classification_queue q
            JOIN fact.observed_institution_position p
              ON p.stock_code = q.stock_code AND p.report_period_end = q.report_period_end
             AND p.primary_holder_observation_id = q.holder_observation_id
            """
        ).fetchone()[0]
    )
    relation_counts["quality_queue_joined_authoritative_positions"] = queue_leak
    _append_check(
        checks,
        "hard_raw_observation_and_queue_isolation",
        source_duplicates == 0 and impossible_scope_actions == 0 and queue_leak == 0,
        "hard",
        {
            "duplicate_holder_observation_ids": source_duplicates,
            "scope_event_rows_coerced_to_exit": impossible_scope_actions,
            "quality_queue_rows_joined_to_authoritative_positions": queue_leak,
        },
    )
    _audit_manager_mode_availability(connection, checks)
    _audit_public_action_authority(connection, config, checks)
    _audit_public_subtype_evidence(connection, checks)


def _audit_manager_mode_availability(
    connection: duckdb.DuckDBPyConnection,
    checks: list[dict[str, Any]],
) -> None:
    """Reject a manager-default release with eligible public products but no managers."""

    public_columns = _relation_columns(connection, "staging.v21_public_source")
    manager_descriptor = "nullif(trim(s.fund_manager), '')"
    descriptor_fields = ["fund_manager"]
    if "fund_company_namespace" in public_columns:
        manager_descriptor = (
            "coalesce(nullif(trim(s.fund_manager), ''), nullif(trim(s.fund_company_namespace), ''))"
        )
        descriptor_fields.append("fund_company_namespace")
    row = _rows(
        connection,
        f"""
        WITH eligible AS (
            SELECT DISTINCT vehicle_id
            FROM fact.observed_institution_position
            WHERE source_authority = 'V21_PRODUCT_DISCLOSURE'
              AND is_count_eligible
        ), source_named AS (
            SELECT DISTINCT e.vehicle_id,
                   {manager_descriptor} AS manager_descriptor
            FROM eligible e
            JOIN staging.v21_public_source s ON s.product_id = e.vehicle_id
            WHERE {manager_descriptor} IS NOT NULL
        ), mapped AS (
            SELECT DISTINCT r.vehicle_id
            FROM bridge.vehicle_party_role r
            WHERE r.party_role = 'MANAGER'
        ), descriptor_mapped AS (
            SELECT DISTINCT n.vehicle_id, n.manager_descriptor
            FROM source_named n
            JOIN bridge.vehicle_party_role r
              ON r.vehicle_id = n.vehicle_id
             AND r.party_role = 'MANAGER'
             AND lower(trim(r.party_name)) = lower(trim(n.manager_descriptor))
        )
        SELECT
            (SELECT count(*) FROM eligible) AS eligible_public_vehicle_count,
            (SELECT count(DISTINCT vehicle_id) FROM source_named) AS source_named_public_vehicle_count,
            (SELECT count(*) FROM source_named) AS source_named_manager_descriptor_count,
            (SELECT count(*) FROM mapped m JOIN eligible e USING (vehicle_id)) AS mapped_manager_vehicle_count,
            (SELECT count(*) FROM descriptor_mapped) AS matched_authoritative_manager_descriptor_count,
            (SELECT count(*) FROM source_named n
             LEFT JOIN descriptor_mapped m
               ON m.vehicle_id = n.vehicle_id AND m.manager_descriptor = n.manager_descriptor
             WHERE m.vehicle_id IS NULL) AS source_named_descriptors_missing_manager,
            (SELECT count(DISTINCT n.vehicle_id) FROM source_named n
             LEFT JOIN descriptor_mapped m
               ON m.vehicle_id = n.vehicle_id AND m.manager_descriptor = n.manager_descriptor
             WHERE m.vehicle_id IS NULL) AS source_named_vehicles_missing_manager
        """,
    )[0]
    eligible = int(row["eligible_public_vehicle_count"])
    mapped = int(row["mapped_manager_vehicle_count"])
    missing_descriptors = int(row["source_named_descriptors_missing_manager"])
    _append_check(
        checks,
        "hard_manager_mode_has_eligible_public_manager_mapping",
        eligible == 0 or (mapped > 0 and missing_descriptors == 0),
        "hard",
        {
            **row,
            "authoritative_manager_descriptor": "coalesce(fund_manager, fund_company_namespace)",
            "available_descriptor_fields": descriptor_fields,
            "reason": "every source-named eligible public product must map to its authoritative manager descriptor",
        },
    )


def _audit_public_action_authority(
    connection: duckdb.DuckDBPyConnection,
    config: InstitutionConfig,
    checks: list[dict[str, Any]],
) -> None:
    """Compare public actions to the frozen V2.1 transition source by disclosure cadence."""

    alias = "institution_audit_base"
    try:
        base_path = str(config.base_db).replace("'", "''")
        connection.execute(f"ATTACH '{base_path}' AS {alias} (READ_ONLY)")
        has_top10 = _catalog_relation_exists(connection, alias, "mart", "fact_top10_transition")
        has_full = _catalog_relation_exists(connection, alias, "mart", "fact_full_transition")
        if not has_top10 and not has_full:
            _append_check(
                checks,
                "hard_public_actions_reconcile_to_v21_transition",
                True,
                "hard",
                {
                    "source_available": False,
                    "reason": "frozen base has no public transition relations to compare",
                },
            )
            return

        source_ctes: list[str] = []
        if has_top10:
            source_ctes.append(
                f"""
                SELECT report_period_end, upper(trim(stock_code)) AS stock_code, product_id,
                       CASE lower(trim(action))
                            WHEN 'new' THEN 'NEW' WHEN 'add' THEN 'ADD' WHEN 'reduce' THEN 'REDUCE'
                            WHEN 'flat' THEN 'FLAT' WHEN 'exit' THEN 'EXIT' ELSE 'UNKNOWN' END AS position_action,
                       'TOP10' AS evidence_scope
                FROM {alias}.mart.fact_top10_transition
                WHERE extract(month FROM report_period_end) IN (3, 9)
                """
            )
        if has_full:
            source_ctes.append(
                f"""
                SELECT report_period_end, upper(trim(stock_code)) AS stock_code, product_id,
                       CASE lower(trim(action))
                            WHEN 'new' THEN 'NEW' WHEN 'add' THEN 'ADD' WHEN 'reduce' THEN 'REDUCE'
                            WHEN 'flat' THEN 'FLAT' WHEN 'exit' THEN 'EXIT' ELSE 'UNKNOWN' END AS position_action,
                       'FULL' AS evidence_scope
                FROM {alias}.mart.fact_full_transition
                WHERE extract(month FROM report_period_end) IN (6, 12)
                """
            )
        source_sql = " UNION ALL ".join(source_ctes)
        row = _rows(
            connection,
            f"""
            WITH expected AS ({source_sql}), observed AS (
                SELECT report_period_end, stock_code, vehicle_id AS product_id, position_action
                FROM fact.observed_institution_position
                WHERE source_authority = 'V21_PRODUCT_DISCLOSURE'
            )
            SELECT count(*) FILTER (WHERE e.position_action <> 'UNKNOWN') AS expected_observed_action_rows,
                   count(*) FILTER (
                       WHERE e.position_action <> 'UNKNOWN'
                         AND o.position_action IS DISTINCT FROM e.position_action
                   ) AS action_mismatch_rows,
                   count(*) FILTER (
                       WHERE e.position_action <> 'UNKNOWN' AND o.position_action = 'UNKNOWN'
                   ) AS expected_action_marked_unknown_rows,
                   count(DISTINCT e.report_period_end) AS compared_period_count
            FROM expected e
            JOIN observed o
              ON o.report_period_end = e.report_period_end
             AND o.stock_code = e.stock_code
             AND o.product_id = e.product_id
            WHERE e.report_period_end >= ? AND e.report_period_end <= ?
            """,
            [config.comparison_baseline, config.formal_max_period_end],
        )[0]
        mismatches = int(row["action_mismatch_rows"])
        _append_check(
            checks,
            "hard_public_actions_reconcile_to_v21_transition",
            mismatches == 0,
            "hard",
            {
                **row,
                "source_available": True,
                "top10_source_available": has_top10,
                "full_source_available": has_full,
                "cadence": {"Q1_Q3": "TOP10", "Q2_Q4": "FULL"},
            },
        )
    except Exception as exc:
        _append_check(
            checks,
            "hard_public_actions_reconcile_to_v21_transition",
            False,
            "hard",
            {"source_available": False, "reason": f"unable to read frozen transition evidence: {exc}"},
        )
    finally:
        try:
            connection.execute(f"DETACH {alias}")
        except duckdb.Error:
            pass


def _audit_public_subtype_evidence(connection: duckdb.DuckDBPyConnection, checks: list[dict[str, Any]]) -> None:
    """Do not permit Chinese index or active evidence to collapse into OTHER silently."""

    row = _rows(
        connection,
        """
        WITH product AS (
            SELECT product_id,
                   max(institution_subtype) AS institution_subtype,
                   max(concat_ws(' ', product_name, representative_share_name, fund_type)) AS descriptor
            FROM staging.v21_public_source
            GROUP BY product_id
        ), classified AS (
            SELECT *,
                   regexp_matches(descriptor, '(指数|ETF|etf|index)') AS index_evidence,
                   regexp_matches(descriptor, '(主动|股票型|混合型|灵活配置|偏股|价值|成长|active)')
                     AND NOT regexp_matches(descriptor, '(指数|ETF|etf|index)') AS active_evidence
            FROM product
        )
        SELECT
            count(*) FILTER (WHERE index_evidence) AS index_evidence_product_count,
            count(*) FILTER (WHERE index_evidence AND institution_subtype = 'INDEX_ETF_PUBLIC_FUND') AS index_classified_product_count,
            count(*) FILTER (WHERE index_evidence AND institution_subtype <> 'INDEX_ETF_PUBLIC_FUND') AS index_misclassified_product_count,
            count(*) FILTER (WHERE active_evidence) AS active_evidence_product_count,
            count(*) FILTER (WHERE active_evidence AND institution_subtype = 'ACTIVE_PUBLIC_FUND') AS active_classified_product_count,
            count(*) FILTER (WHERE active_evidence AND institution_subtype <> 'ACTIVE_PUBLIC_FUND') AS active_misclassified_product_count
        FROM classified
        """,
    )[0]
    index_evidence = int(row["index_evidence_product_count"])
    active_evidence = int(row["active_evidence_product_count"])
    index_classified = int(row["index_classified_product_count"])
    active_classified = int(row["active_classified_product_count"])
    passed = (
        int(row["index_misclassified_product_count"]) == 0
        and int(row["active_misclassified_product_count"]) == 0
        and (index_evidence == 0 or index_classified > 0)
        and (active_evidence == 0 or active_classified > 0)
    )
    _append_check(
        checks,
        "hard_public_subtypes_match_source_evidence",
        passed,
        "hard",
        row,
    )


def _finalize(
    config: InstitutionConfig,
    checks: list[dict[str, Any]],
    relation_counts: dict[str, int],
    *,
    hard: bool,
    started_at: str,
    write_manifest: bool,
    run_id: str | None = None,
    artifact_hashes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    status = "PASSED" if _all_passed(checks) else "FAILED"
    artifacts = artifact_hashes or _release_artifact_hashes(config)
    result: dict[str, Any] = {
        "artifact": "institution-v2.2-release-audit",
        "audit_contract_version": _AUDIT_CONTRACT_VERSION,
        "status": status,
        "hard": hard,
        "started_at_utc": started_at,
        "completed_at_utc": _utc_now(),
        "institution_schema_version": INSTITUTION_SCHEMA_VERSION,
        "base_schema_version": BASE_SCHEMA_VERSION,
        "formal_max_period_end": config.formal_max_period_end.isoformat(),
        "q2_included": False,
        "sidecar_db": str(config.output_db),
        "base_db": str(config.base_db),
        "run_id": run_id,
        "checks": checks,
        "evidence": {"relation_counts": relation_counts},
        # Audit manifests are deliberately excluded from this value.  Otherwise
        # writing a manifest would change the bytes it attempts to attest.
        "artifact_hashes": artifacts,
    }
    if write_manifest:
        config.runtime_dir.mkdir(parents=True, exist_ok=True)
        target = config.runtime_dir / ("institution_release_hard_audit.json" if hard else "institution_release_audit.json")
        result["manifest_path"] = str(target)
        _atomic_json(target, result)
    return result


def _passed_run_id(metadata: dict[str, Any] | None) -> str | None:
    if metadata is None:
        return None
    rows = [row for row in metadata["manifests"] if row["status"] == "PASSED"]
    return str(rows[0]["run_id"]) if len(rows) == 1 else None


def _audit_normal_manifest_contract(
    config: InstitutionConfig,
    run_id: str | None,
    artifact_hashes: dict[str, Any],
    checks: list[dict[str, Any]],
) -> None:
    """Require a passed normal audit of the exact bytes hard audit is approving."""

    normal_path = config.runtime_dir / "institution_release_audit.json"
    if not normal_path.is_file():
        _append_check(
            checks,
            "hard_normal_audit_hash_contract",
            False,
            "hard",
            {"normal_manifest_path": str(normal_path), "reason": "normal audit manifest is absent"},
        )
        return
    try:
        normal = json.loads(normal_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _append_check(
            checks,
            "hard_normal_audit_hash_contract",
            False,
            "hard",
            {"normal_manifest_path": str(normal_path), "reason": f"normal audit manifest is unreadable: {exc}"},
        )
        return

    expected_sidecar = str(config.output_db.resolve())
    normal_sidecar = str(Path(str(normal.get("sidecar_db", ""))).resolve()) if normal.get("sidecar_db") else None
    normal_hashes = normal.get("artifact_hashes")
    failures: list[str] = []
    if normal.get("artifact") != "institution-v2.2-release-audit":
        failures.append("artifact")
    if normal.get("audit_contract_version") != _AUDIT_CONTRACT_VERSION:
        failures.append("audit_contract_version")
    if normal.get("hard") is not False:
        failures.append("normal_manifest_must_not_be_hard")
    if normal.get("status") != "PASSED":
        failures.append("normal_status")
    if normal.get("run_id") != run_id:
        failures.append("run_id")
    if normal_sidecar != expected_sidecar:
        failures.append("sidecar_db")
    if not isinstance(normal_hashes, dict):
        failures.append("artifact_hashes_missing")
        differences: list[str] = []
    else:
        differences = _artifact_hash_differences(normal_hashes, artifact_hashes)
        if differences:
            failures.append("artifact_hashes")

    mandatory = _missing_release_artifacts(artifact_hashes)
    if mandatory:
        failures.append("required_release_artifacts_missing")
    _append_check(
        checks,
        "hard_normal_audit_hash_contract",
        not failures,
        "hard",
        {
            "normal_manifest_path": str(normal_path),
            "expected_run_id": run_id,
            "normal_run_id": normal.get("run_id"),
            "expected_sidecar_db": expected_sidecar,
            "normal_sidecar_db": normal_sidecar,
            "artifact_differences": differences,
            "missing_release_artifacts": mandatory,
            "failures": failures,
        },
    )


def _release_artifact_hashes(config: InstitutionConfig) -> dict[str, Any]:
    """Fingerprint every release input/output without touching audit manifests."""

    package_dir = Path(__file__).resolve().parent
    implementation_files = sorted(
        [path for path in package_dir.glob("institution_*.py") if path.is_file()]
        + [path for path in (package_dir / "institutions").rglob("*.py") if path.is_file()],
        key=lambda path: path.relative_to(package_dir).as_posix(),
    )
    implementation = _files_fingerprint(package_dir, implementation_files)
    normalized = _tree_fingerprint(config.normalized_dir)
    report_files = _named_files_fingerprint(config.report_dir, _REPORT_FILES)
    export_files = _named_files_fingerprint(config.export_dir, _EXPORT_FILES)
    web_dist = _tree_fingerprint(config.output_db.parent / "web-dist")
    contract: dict[str, Any] = {
        "contract_version": _AUDIT_CONTRACT_VERSION,
        "sidecar_db": _file_fingerprint(config.output_db),
        "base_db": _file_fingerprint(config.base_db),
        "normalized_company_inputs": normalized,
        "institution_implementation": implementation,
        "institution_config": _file_fingerprint(config.config_path),
        "report_outputs": report_files,
        "export_outputs": export_files,
        "published_web_dist": web_dist,
    }
    contract["aggregate_sha256"] = _canonical_sha256(contract)
    return contract


def _file_fingerprint(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.is_file():
        return {"path": str(resolved), "state": "MISSING", "sha256": _constant_hash("MISSING"), "size_bytes": 0}
    try:
        return {
            "path": str(resolved),
            "state": "PRESENT",
            "sha256": _sha256_file(resolved),
            "size_bytes": resolved.stat().st_size,
        }
    except OSError as exc:
        return {
            "path": str(resolved),
            "state": "ERROR",
            "sha256": _constant_hash("ERROR"),
            "size_bytes": None,
            "reason": str(exc),
        }


def _files_fingerprint(root: Path, files: list[Path]) -> dict[str, Any]:
    entries = [_relative_file_fingerprint(root, path) for path in files]
    return _fingerprint_entries(entries)


def _named_files_fingerprint(root: Path, names: tuple[str, ...]) -> dict[str, Any]:
    entries = [_relative_file_fingerprint(root, root / name) for name in names]
    return _fingerprint_entries(entries)


def _tree_fingerprint(root: Path) -> dict[str, Any]:
    resolved = root.resolve()
    if not resolved.is_dir():
        return {
            "path": str(resolved),
            "state": "EMPTY",
            "file_count": 0,
            "files": [],
            "sha256": _constant_hash("EMPTY"),
        }
    files = sorted((path for path in resolved.rglob("*") if path.is_file()), key=lambda path: path.as_posix())
    entries = [_relative_file_fingerprint(resolved, path) for path in files]
    result = _fingerprint_entries(entries)
    result["path"] = str(resolved)
    return result


def _relative_file_fingerprint(root: Path, path: Path) -> dict[str, Any]:
    fingerprint = _file_fingerprint(path)
    fingerprint["path"] = path.resolve().relative_to(root.resolve()).as_posix()
    return fingerprint


def _fingerprint_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    state = "PRESENT" if entries and all(entry["state"] == "PRESENT" for entry in entries) else "EMPTY"
    if any(entry["state"] == "ERROR" for entry in entries):
        state = "ERROR"
    elif any(entry["state"] == "MISSING" for entry in entries):
        state = "PARTIAL" if any(entry["state"] == "PRESENT" for entry in entries) else "MISSING"
    return {
        "state": state,
        "file_count": len(entries),
        "files": entries,
        "sha256": _canonical_sha256(entries) if entries else _constant_hash("EMPTY"),
    }


def _missing_release_artifacts(artifact_hashes: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    for key in ("report_outputs", "export_outputs", "published_web_dist"):
        value = artifact_hashes[key]
        if value.get("state") != "PRESENT":
            missing.append(key)
    return missing


def _artifact_hash_differences(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    keys = sorted(set(expected).union(actual).difference({"aggregate_sha256"}))
    differences = [key for key in keys if expected.get(key) != actual.get(key)]
    if expected.get("aggregate_sha256") != actual.get("aggregate_sha256") and not differences:
        differences.append("aggregate_sha256")
    return differences


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _constant_hash(label: str) -> str:
    return hashlib.sha256(label.encode("ascii")).hexdigest()


from .fileutil import sha256_file as _sha256_file  # 8a: centralized in fileutil


def _append_check(
    checks: list[dict[str, Any]],
    check_id: str,
    passed: bool,
    category: str,
    evidence: dict[str, Any],
) -> None:
    checks.append({"id": check_id, "category": category, "passed": bool(passed), "evidence": evidence})


def _all_passed(checks: Iterable[dict[str, Any]]) -> bool:
    return bool(list(checks)) and all(check["passed"] for check in checks)


from .dbutil import relation_columns_catalog as _relation_columns, relation_exists as _relation_exists  # 8f: centralized in dbutil


def _catalog_relation_exists(
    connection: duckdb.DuckDBPyConnection,
    catalog: str,
    schema: str,
    name: str,
) -> bool:
    return bool(
        connection.execute(
            """
            SELECT 1 FROM duckdb_tables()
            WHERE database_name = ? AND schema_name = ? AND table_name = ?
            LIMIT 1
            """,
            [catalog, schema, name],
        ).fetchone()
    )


def _relations_with_column(connection: duckdb.DuckDBPyConnection, column: str) -> list[str]:
    rows = _rows(
        connection,
        """
        SELECT table_schema, table_name FROM information_schema.columns
        WHERE column_name = ? AND table_schema NOT IN ('information_schema', 'pg_catalog')
        ORDER BY table_schema, table_name
        """,
        [column],
    )
    return [f"{row['table_schema']}.{row['table_name']}" for row in rows]


def _rows(connection: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    cursor = connection.execute(sql, params or [])
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


from .dbutil import quote_qualified_identifier as _identifier  # 8e: centralized in dbutil


def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


from .timeutil import now_utc_z as _utc_now  # 8c: centralized in timeutil (Z suffix preserved)


from .fileutil import write_json_atomic as _fu_write_json_atomic  # 8g: centralized in fileutil


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    _fu_write_json_atomic(path, payload, pretty=True, fsync=True, newline="\n")
