"""Read-only query helpers for the Institution V2.2 DuckDB sidecar."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .institution_config import (
    COUNT_UNITS,
    INSTITUTION_SCHEMA_VERSION,
    InstitutionConfig,
    verify_base_sha256,
)


MAX_PAGE_SIZE = 500
INSTITUTION_CLASSES = frozenset(
    {
        "PUBLIC_FUND",
        "SOCIAL_PENSION",
        "BANK_INSURANCE",
        "PRIVATE_FUND",
        "EMPLOYEE_INTERNAL",
        "OTHER_PROFESSIONAL",
        "NOMINEE_CHANNEL",
        "UNCLASSIFIED",
    }
)
SCOPE_FAMILIES = frozenset({"PUBLIC_FUND", "COMPANY_TOP10_TOTAL", "COMPANY_TOP10_FLOAT"})

# Authoritative holdings endpoints only accept PUBLISHABLE or an explicit
# classification_confidence code (see institutions/models.py ClassificationConfidence,
# excluding UNCLASSIFIED which is a queue concern, not a holdings filter).
AUTHORITATIVE_CONFIDENCE_CODES = (
    "EXACT_REGISTRY",
    "EXACT_ALIAS",
    "RULE_HIGH",
    "RULE_MEDIUM",
    "MANUAL_VERIFIED",
)
AUTHORITATIVE_QUALITY_FILTERS = ("PUBLISHABLE", *AUTHORITATIVE_CONFIDENCE_CODES)
# Manual-review queue semantics.  These are served by the institution-quality
# endpoint via ``queue_status`` and are rejected by the authoritative endpoints.
QUEUE_QUALITY_STATUSES = ("REVIEW_REQUIRED", "QUARANTINED", "UNCLASSIFIED")


from .query_common import QueryErrorBase  # 8h-3: shared error base


class InstitutionQueryError(QueryErrorBase):
    status_code = 500
    code = "institution_query_error"


class InstitutionQueryValidationError(InstitutionQueryError):
    status_code = 422
    code = "invalid_institution_parameter"


class InstitutionPublishedDataError(InstitutionQueryError):
    status_code = 503
    code = "institution_published_data_unavailable"


@dataclass(frozen=True, slots=True)
class InstitutionRelease:
    run_id: str
    base_schema_version: str
    institution_schema_version: str
    release_status: str
    base_sha256: str


@dataclass(frozen=True, slots=True)
class InstitutionQueryResult:
    items: list[dict[str, Any]]
    total: int
    page: int
    page_size: int
    definitions: dict[str, str]
    applied_filters: dict[str, Any]
    base_schema_version: str = ""
    institution_schema_version: str = ""
    run_id: str = ""
    release_status: str = ""
    stock_header: dict[str, Any] | None = None
    composition: list[dict[str, Any]] | None = None
    timeline: list[dict[str, Any]] | None = None
    current_positions: list[dict[str, Any]] | None = None
    external_totals: dict[str, Any] | None = None
    employee_internal_totals: dict[str, Any] | None = None
    excluded_totals: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "items": self.items,
            "rows": self.items,
            "total": self.total,
            "page": self.page,
            "page_size": self.page_size,
            "definitions": self.definitions,
            "applied_filters": self.applied_filters,
            "base_schema_version": self.base_schema_version,
            "institution_schema_version": self.institution_schema_version,
            "run_id": self.run_id,
            "release_status": self.release_status,
        }
        if self.stock_header is not None:
            payload["stock_header"] = self.stock_header
        if self.composition is not None:
            payload["composition"] = self.composition
        if self.timeline is not None:
            payload["timeline"] = self.timeline
        if self.current_positions is not None:
            payload["current_positions"] = self.current_positions
            payload["positions"] = self.current_positions
        if self.external_totals is not None:
            payload["external_totals"] = self.external_totals
        if self.employee_internal_totals is not None:
            payload["employee_internal_totals"] = self.employee_internal_totals
        if self.excluded_totals is not None:
            payload["excluded_totals"] = self.excluded_totals
        return payload


def get_institution_types(config: Any, *, period: str | date | None = None) -> dict[str, Any]:
    """Return taxonomy, filter dimensions, rollups, and non-overlapping totals."""

    with read_institution_connection(config) as (connection, release):
        selected_period = _period_value(config, period, connection, release)
        items = _fetch_dicts(
            connection,
            """
            SELECT v.institution_class, v.institution_subtype,
                   bool_or(v.is_external_institution) AS is_external_institution,
                   bool_or(v.is_long_term_capital) AS is_long_term_capital,
                   bool_or(v.is_active_secondary_market) AS is_active_secondary_market,
                   bool_or(v.is_employee_internal_capital) AS is_employee_internal_capital,
                   bool_or(v.is_count_eligible) AS is_count_eligible,
                   count(DISTINCT v.vehicle_id) AS vehicle_count
            FROM dim.investment_vehicle v
            WHERE v.run_id = ? AND v.institution_schema_version = ?
              AND EXISTS (
                  SELECT 1 FROM fact.observed_institution_position p
                  WHERE p.run_id = v.run_id AND p.vehicle_id = v.vehicle_id
                    AND p.report_period_end = ?
              )
            GROUP BY v.institution_class, v.institution_subtype
            ORDER BY v.institution_class, v.institution_subtype
            """,
            [release.run_id, release.institution_schema_version, selected_period],
        )
        taxonomy = _fetch_dicts(
            connection,
            """
            SELECT institution_class, institution_subtype, is_external_institution,
                   is_long_term_capital, is_active_secondary_market,
                   is_employee_internal_capital, is_count_eligible
            FROM staging.institution_taxonomy ORDER BY institution_class, institution_subtype
            """,
            [],
        )
        periods = [
            row["report_period_end"]
            for row in _fetch_dicts(
                connection,
                """
                SELECT DISTINCT report_period_end FROM staging.formal_period_pair
                ORDER BY report_period_end
                """,
                [],
            )
        ]
        scope_families = sorted(SCOPE_FAMILIES)
        industries = [
            row["industry_l2_name"]
            for row in _fetch_dicts(
                connection,
                """
                SELECT DISTINCT industry_l2_name FROM fact.observed_institution_position
                WHERE run_id = ? AND industry_l2_name IS NOT NULL AND trim(industry_l2_name) <> ''
                ORDER BY industry_l2_name
                """,
                [release.run_id],
            )
        ]
        concepts = [
            row["concept"]
            for row in _fetch_dicts(
                connection,
                """
                SELECT DISTINCT trim(tag) AS concept
                FROM fact.observed_institution_position,
                     unnest(string_split(coalesce(concept_tags, ''), ';')) tags(tag)
                WHERE run_id = ? AND trim(tag) <> '' ORDER BY concept
                """,
                [release.run_id],
            )
        ]
        rollups = _fetch_dicts(
            connection,
            """
            WITH positions AS (
                SELECT * FROM fact.observed_institution_position
                WHERE run_id = ? AND institution_schema_version = ? AND report_period_end = ?
            ), managers AS (
                SELECT p.institution_class, count(DISTINCT r.party_entity_id) AS manager_count
                FROM positions p
                LEFT JOIN bridge.vehicle_party_role r
                  ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id AND r.party_role = 'MANAGER'
                 AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
                 AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
                WHERE p.is_count_eligible GROUP BY p.institution_class
            )
            SELECT p.institution_class AS class_code, p.institution_class AS class_label,
                   coalesce(any_value(m.manager_count), 0) AS manager_count,
                   count(DISTINCT p.vehicle_id) FILTER (WHERE p.is_count_eligible) AS vehicle_count,
                   count(DISTINCT p.stock_code) AS stock_count, count(*) AS position_count,
                   sum(p.observed_shares) AS observed_shares,
                   sum(p.observed_market_value) AS observed_market_value,
                   NULL::DOUBLE AS ownership_float_ratio,
                   bool_or(p.is_external_institution) AS is_external,
                   bool_or(p.is_long_term_capital) AS is_long_term_capital,
                   bool_or(p.is_active_secondary_market) AS is_active_secondary_market,
                   bool_or(p.is_employee_internal_capital) AS is_employee_internal,
                   bool_or(p.is_count_eligible) AS count_eligible,
                   bool_or(p.disclosure_scope_family <> 'PUBLIC_FUND') AS lower_bound,
                   bool_and(CASE WHEN p.disclosure_scope_family = 'PUBLIC_FUND' THEN TRUE
                                 ELSE coalesce(p.scope_comparable, FALSE) END) AS scope_comparable,
                   string_split(string_agg(DISTINCT p.disclosure_scope_family, ',' ORDER BY p.disclosure_scope_family), ',') AS disclosure_scope_families,
                   CASE WHEN count(DISTINCT p.classification_confidence) = 1
                        THEN any_value(p.classification_confidence) ELSE 'MIXED' END AS classification_confidence
            FROM positions p LEFT JOIN managers m USING (institution_class)
            GROUP BY p.institution_class ORDER BY p.institution_class
            """,
            [release.run_id, release.institution_schema_version, selected_period],
        )
        external_totals = _position_summary(connection, release, selected_period, "external")
        employee_internal_totals = _position_summary(connection, release, selected_period, "employee_internal")
        excluded_totals = _position_summary(connection, release, selected_period, "excluded")

    classes = []
    for class_code in sorted({row["institution_class"] for row in taxonomy}):
        subtype_rows = [row for row in taxonomy if row["institution_class"] == class_code]
        classes.append(
            {
                "code": class_code,
                "label": class_code,
                "subtypes": [
                    {"code": row["institution_subtype"], "label": row["institution_subtype"]}
                    for row in subtype_rows
                ],
            }
        )
    scope_options = [
        {
            "code": family,
            "label": family,
            "always_lower_bound": family != "PUBLIC_FUND",
        }
        for family in scope_families
    ]
    meta = {
        "periods": periods,
        "classes": classes,
        "scope_families": scope_options,
        "industries": industries,
        "concepts": concepts,
        # Only PUBLISHABLE is advertised: it is the sole quality filter the UI
        # dropdown may expose (F-02 review).  Explicit classification-confidence
        # codes remain valid API values for fact-side endpoints but are not
        # presentation-side filters and must not be advertised into dropdowns.
        "qualities": [{"code": "PUBLISHABLE", "label": "可发布"}],
        "default_scope_family": "PUBLIC_FUND" if "PUBLIC_FUND" in scope_families else (scope_families[0] if scope_families else None),
        "run_id": release.run_id,
        "status": release.release_status,
        "base_schema_version": release.base_schema_version,
        "institution_schema_version": release.institution_schema_version,
        "max_formal_period": periods[-1] if periods else _serialize(selected_period),
    }
    return {
        "base_schema_version": release.base_schema_version,
        "institution_schema_version": release.institution_schema_version,
        "run_id": release.run_id,
        "release_status": release.release_status,
        "period": _serialize(selected_period),
        "items": items,
        "periods": periods,
        "classes": classes,
        "subtypes": taxonomy,
        "scope_families": scope_options,
        "industries": industries,
        "concepts": concepts,
        "rollups": rollups,
        "class_rollups": rollups,
        "external_totals": external_totals,
        "employee_internal_totals": employee_internal_totals,
        "excluded_totals": excluded_totals,
        "meta": meta,
        "definitions": _definitions(),
    }


def get_institutions(
    config: Any,
    *,
    period: str | date | None = None,
    institution_class: str | None = None,
    subtype: str | None = None,
    disclosure_scope_family: str | None = None,
    count_unit: str | None = None,
    min_count: int = 0,
    quality: str | None = None,
    industry: str | None = None,
    concept: str | None = None,
    query: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> InstitutionQueryResult:
    """Search vehicles, distinct owners, and managers without manager amount allocation."""

    unit = _count_unit(config, count_unit)
    minimum = _minimum_count(min_count)
    search_query = _search_query(query)
    with read_institution_connection(config) as (connection, release):
        selected_period = _period_value(config, period, connection, release)
        page, page_size = _pagination(config, page, page_size)
        where, params = _position_filters(
            selected_period=selected_period,
            institution_class=institution_class,
            subtype=subtype,
            disclosure_scope_family=disclosure_scope_family,
            quality=quality,
            industry=industry,
            concept=concept,
        )
        where.extend(["p.run_id = ?", "p.institution_schema_version = ?"])
        params.extend([release.run_id, release.institution_schema_version])
        common_sql = """
            WITH filtered_positions AS (
                SELECT p.* FROM fact.observed_institution_position p WHERE """ + " AND ".join(where) + """
            ), vehicle_roles AS (
                SELECT p.vehicle_id,
                       string_split(string_agg(DISTINCT r.party_role, ',' ORDER BY r.party_role), ',') AS roles,
                       count(DISTINCT r.party_entity_id) FILTER (WHERE r.party_role = 'MANAGER') AS manager_count
                FROM (SELECT DISTINCT run_id, report_period_end, vehicle_id FROM filtered_positions) p
                LEFT JOIN bridge.vehicle_party_role r
                  ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id
                 AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
                 AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
                GROUP BY p.vehicle_id
            ), vehicle_result AS (
                SELECT p.run_id, p.report_period_end, p.vehicle_id AS institution_id,
                       any_value(v.vehicle_name) AS institution_name, 'VEHICLE' AS entity_kind,
                       any_value(p.institution_class) AS institution_class,
                       any_value(p.institution_subtype) AS institution_subtype,
                       bool_or(p.is_external_institution) AS is_external_institution,
                       bool_or(p.is_long_term_capital) AS is_long_term_capital,
                       bool_or(p.is_active_secondary_market) AS is_active_secondary_market,
                       bool_or(p.is_employee_internal_capital) AS is_employee_internal_capital,
                       sum(p.observed_shares) AS observed_shares,
                       sum(p.observed_market_value) AS observed_market_value,
                       count(DISTINCT p.stock_code) AS stock_count, count(*) AS position_count,
                       CASE WHEN count(DISTINCT p.classification_confidence) = 1
                            THEN any_value(p.classification_confidence) ELSE 'MIXED' END AS classification_confidence,
                       CASE WHEN count(DISTINCT p.disclosure_scope) = 1
                            THEN any_value(p.disclosure_scope) ELSE 'MIXED_SCOPE' END AS disclosure_scope,
                       CASE WHEN count(DISTINCT p.disclosure_scope_family) = 1
                            THEN any_value(p.disclosure_scope_family) ELSE 'MIXED' END AS disclosure_scope_family,
                       string_split(string_agg(DISTINCT p.disclosure_scope_family, ',' ORDER BY p.disclosure_scope_family), ',') AS disclosure_scope_families,
                       CASE WHEN bool_or(p.is_count_eligible) THEN 1 ELSE 0 END::BIGINT AS vehicle_count,
                       coalesce(any_value(role.manager_count), 0) AS manager_count,
                       coalesce(any_value(role.roles), ['BENEFICIAL_OWNER']) AS roles,
                       bool_and(CASE WHEN p.disclosure_scope_family = 'PUBLIC_FUND' THEN TRUE
                                     ELSE coalesce(p.scope_comparable, FALSE) END) AS scope_comparable,
                       bool_or(p.disclosure_scope_family <> 'PUBLIC_FUND') AS lower_bound,
                       string_agg(DISTINCT p.source_authority, ',' ORDER BY p.source_authority) AS source_authority,
                       'OBSERVED' AS observation_status
                FROM filtered_positions p
                JOIN dim.investment_vehicle v ON v.run_id = p.run_id AND v.vehicle_id = p.vehicle_id
                LEFT JOIN vehicle_roles role ON role.vehicle_id = p.vehicle_id
                GROUP BY p.run_id, p.report_period_end, p.vehicle_id
            ), owner_managers AS (
                SELECT p.entity_id, count(DISTINCT r.party_entity_id) AS manager_count
                FROM (SELECT DISTINCT run_id, report_period_end, entity_id, vehicle_id FROM filtered_positions) p
                LEFT JOIN bridge.vehicle_party_role r
                  ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id AND r.party_role = 'MANAGER'
                 AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
                 AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
                GROUP BY p.entity_id
            ), owner_result AS (
                SELECT p.run_id, p.report_period_end, p.entity_id AS institution_id,
                       any_value(e.entity_name) AS institution_name, 'OWNER' AS entity_kind,
                       any_value(p.institution_class) AS institution_class,
                       any_value(p.institution_subtype) AS institution_subtype,
                       bool_or(p.is_external_institution) AS is_external_institution,
                       bool_or(p.is_long_term_capital) AS is_long_term_capital,
                       bool_or(p.is_active_secondary_market) AS is_active_secondary_market,
                       bool_or(p.is_employee_internal_capital) AS is_employee_internal_capital,
                       sum(p.observed_shares) AS observed_shares,
                       sum(p.observed_market_value) AS observed_market_value,
                       count(DISTINCT p.stock_code) AS stock_count, count(*) AS position_count,
                       CASE WHEN count(DISTINCT p.classification_confidence) = 1
                            THEN any_value(p.classification_confidence) ELSE 'MIXED' END AS classification_confidence,
                       CASE WHEN count(DISTINCT p.disclosure_scope) = 1
                            THEN any_value(p.disclosure_scope) ELSE 'MIXED_SCOPE' END AS disclosure_scope,
                       CASE WHEN count(DISTINCT p.disclosure_scope_family) = 1
                            THEN any_value(p.disclosure_scope_family) ELSE 'MIXED' END AS disclosure_scope_family,
                       string_split(string_agg(DISTINCT p.disclosure_scope_family, ',' ORDER BY p.disclosure_scope_family), ',') AS disclosure_scope_families,
                       count(DISTINCT p.vehicle_id) FILTER (WHERE p.is_count_eligible) AS vehicle_count,
                       coalesce(any_value(manager.manager_count), 0) AS manager_count,
                       ['BENEFICIAL_OWNER'] AS roles,
                       bool_and(CASE WHEN p.disclosure_scope_family = 'PUBLIC_FUND' THEN TRUE
                                     ELSE coalesce(p.scope_comparable, FALSE) END) AS scope_comparable,
                       bool_or(p.disclosure_scope_family <> 'PUBLIC_FUND') AS lower_bound,
                       string_agg(DISTINCT p.source_authority, ',' ORDER BY p.source_authority) AS source_authority,
                       'OBSERVED' AS observation_status
                FROM filtered_positions p
                JOIN dim.institution_entity e ON e.run_id = p.run_id AND e.entity_id = p.entity_id
                LEFT JOIN owner_managers manager ON manager.entity_id = p.entity_id
                WHERE NOT EXISTS (
                    SELECT 1 FROM filtered_positions vehicle WHERE vehicle.vehicle_id = p.entity_id
                )
                GROUP BY p.run_id, p.report_period_end, p.entity_id
            ), manager_result AS (
                SELECT p.run_id, p.report_period_end, r.party_entity_id AS institution_id,
                       any_value(e.entity_name) AS institution_name, 'MANAGER' AS entity_kind,
                       any_value(e.institution_class) AS institution_class,
                       any_value(e.institution_subtype) AS institution_subtype,
                       FALSE AS is_external_institution, FALSE AS is_long_term_capital,
                       FALSE AS is_active_secondary_market, FALSE AS is_employee_internal_capital,
                       NULL::DOUBLE AS observed_shares, NULL::DOUBLE AS observed_market_value,
                       count(DISTINCT p.stock_code) AS stock_count, count(*) AS position_count,
                       any_value(e.classification_confidence) AS classification_confidence,
                       CASE WHEN count(DISTINCT p.disclosure_scope) = 1
                            THEN any_value(p.disclosure_scope) ELSE 'MIXED_SCOPE' END AS disclosure_scope,
                       CASE WHEN count(DISTINCT p.disclosure_scope_family) = 1
                            THEN any_value(p.disclosure_scope_family) ELSE 'MIXED' END AS disclosure_scope_family,
                       string_split(string_agg(DISTINCT p.disclosure_scope_family, ',' ORDER BY p.disclosure_scope_family), ',') AS disclosure_scope_families,
                       count(DISTINCT p.vehicle_id) FILTER (WHERE p.is_count_eligible) AS vehicle_count,
                       1::BIGINT AS manager_count, ['MANAGER'] AS roles,
                       bool_and(CASE WHEN p.disclosure_scope_family = 'PUBLIC_FUND' THEN TRUE
                                     ELSE coalesce(p.scope_comparable, FALSE) END) AS scope_comparable,
                       bool_or(p.disclosure_scope_family <> 'PUBLIC_FUND') AS lower_bound,
                       string_agg(DISTINCT p.source_authority, ',' ORDER BY p.source_authority) AS source_authority,
                       'OBSERVED' AS observation_status
                FROM filtered_positions p
                JOIN bridge.vehicle_party_role r
                  ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id AND r.party_role = 'MANAGER'
                 AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
                 AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
                JOIN dim.institution_entity e ON e.run_id = r.run_id AND e.entity_id = r.party_entity_id
                GROUP BY p.run_id, p.report_period_end, r.party_entity_id
            ), result AS (
                SELECT * FROM vehicle_result UNION ALL SELECT * FROM owner_result UNION ALL SELECT * FROM manager_result
            )
        """
        search_sql = ""
        search_params: list[Any] = []
        if search_query is not None:
            pattern = f"%{search_query.lower()}%"
            search_sql = """
                AND (
                    lower(institution_id) LIKE ? OR lower(institution_name) LIKE ? OR EXISTS (
                        SELECT 1 FROM dim.holder_alias alias
                        WHERE alias.run_id = result.run_id
                          AND (alias.vehicle_id = result.institution_id OR alias.entity_id = result.institution_id)
                          AND (lower(alias.raw_holder_name) LIKE ? OR lower(coalesce(alias.normalized_holder_name, '')) LIKE ?)
                    )
                )
            """
            search_params = [pattern, pattern, pattern, pattern]
        total = int(
            connection.execute(
                common_sql + f"SELECT count(*) FROM result WHERE {unit}_count >= ?" + search_sql,
                [*params, minimum, *search_params],
            ).fetchone()[0]
        )
        items = _fetch_dicts(
            connection,
            common_sql
            + f"SELECT * FROM result WHERE {unit}_count >= ? " + search_sql
            + " ORDER BY observed_market_value DESC NULLS LAST, entity_kind, institution_id ASC LIMIT ? OFFSET ?",
            [*params, minimum, *search_params, page_size, (page - 1) * page_size],
        )
    return _result(
        items,
        total,
        page,
        page_size,
        {
            "period": _serialize(selected_period),
            "institution_class": institution_class,
            "subtype": subtype,
            "disclosure_scope_family": disclosure_scope_family,
            "count_unit": unit,
            "min_count": minimum,
            "quality": quality,
            "industry": industry,
            "concept": concept,
            "query": search_query,
        },
        release=release,
    )


def get_institution(
    config: Any,
    institution_id: str,
    *,
    period: str | date | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Return one vehicle/owner/manager with current holdings and quarterly timeline."""

    normalized_id = _text("institution_id", institution_id, required=True)
    with read_institution_connection(config) as (connection, release):
        selected_period = _period_value(config, period, connection, release)
        page, page_size = _pagination(config, page, page_size)
        vehicle_rows = _fetch_dicts(
            connection,
            "SELECT * FROM dim.investment_vehicle WHERE run_id = ? AND institution_schema_version = ? AND vehicle_id = ?",
            [release.run_id, release.institution_schema_version, normalized_id],
        )
        entity_rows = _fetch_dicts(
            connection,
            "SELECT * FROM dim.institution_entity WHERE run_id = ? AND institution_schema_version = ? AND entity_id = ?",
            [release.run_id, release.institution_schema_version, normalized_id],
        )
        if not vehicle_rows and not entity_rows:
            raise InstitutionQueryValidationError("institution_id is not present in the published sidecar")
        if vehicle_rows:
            institution = vehicle_rows[0]
            entity_kind = "VEHICLE"
            institution_name = institution["vehicle_name"]
            institution_class = institution["institution_class"]
            institution_subtype = institution["institution_subtype"]
        else:
            institution = entity_rows[0]
            entity_kind = "MANAGER" if institution["entity_kind"] == "MANAGER" else "OWNER"
            institution_name = institution["entity_name"]
            institution_class = institution["institution_class"]
            institution_subtype = institution["institution_subtype"]
        roles = _fetch_dicts(
            connection,
            """
            SELECT party_entity_id, party_name, party_role, evidence_source, classification_confidence, manual_review_status
            FROM bridge.vehicle_party_role WHERE run_id = ? AND institution_schema_version = ?
              AND (vehicle_id = ? OR party_entity_id = ?)
              AND (effective_from IS NULL OR effective_from <= ?)
              AND (effective_to IS NULL OR effective_to >= ?)
            ORDER BY vehicle_id, party_role, party_entity_id
            """,
            [
                release.run_id,
                release.institution_schema_version,
                normalized_id,
                normalized_id,
                selected_period,
                selected_period,
            ],
        )
        related_sql = "p.vehicle_id = ?" if entity_kind == "VEHICLE" else """
            EXISTS (
                SELECT 1 FROM bridge.vehicle_party_role related
                WHERE related.run_id = p.run_id AND related.vehicle_id = p.vehicle_id
                  AND related.party_entity_id = ?
                  AND (related.effective_from IS NULL OR related.effective_from <= p.report_period_end)
                  AND (related.effective_to IS NULL OR related.effective_to >= p.report_period_end)
            )
        """
        total = int(
            connection.execute(
                "SELECT count(*) FROM fact.observed_institution_position p "
                f"WHERE p.run_id = ? AND p.institution_schema_version = ? AND p.report_period_end = ? AND {related_sql}",
                [release.run_id, release.institution_schema_version, selected_period, normalized_id],
            ).fetchone()[0]
        )
        holdings = _fetch_dicts(
            connection,
            f"""
            WITH manager_names AS (
                SELECT vehicle_id, list_sort(list(DISTINCT party_name)) AS manager_names
                FROM bridge.vehicle_party_role
                WHERE run_id = ? AND party_role = 'MANAGER'
                  AND (effective_from IS NULL OR effective_from <= ?)
                  AND (effective_to IS NULL OR effective_to >= ?)
                GROUP BY vehicle_id
            ), scope_events AS (
                SELECT report_period_end, stock_code, vehicle_id, disclosure_scope_family,
                       CASE WHEN count(DISTINCT scope_event) = 1 THEN any_value(scope_event)
                            ELSE 'SCOPE_NOT_COMPARABLE' END AS scope_event,
                       bool_and(scope_comparable) AS event_scope_comparable
                FROM fact.institution_scope_event WHERE run_id = ?
                GROUP BY report_period_end, stock_code, vehicle_id, disclosure_scope_family
            )
            SELECT 'POSITION:' || cast(p.report_period_end AS VARCHAR) || ':' || p.stock_code || ':' || p.vehicle_id AS position_id,
                   p.*, vehicle.vehicle_name, coalesce(manager.manager_names, []) AS manager_names,
                   CASE WHEN p.disclosure_scope_family = 'COMPANY_TOP10_FLOAT'
                        THEN p.reported_ownership_ratio END AS ownership_float_ratio,
                   coalesce(event.scope_event, '') AS scope_event,
                   CASE WHEN p.disclosure_scope_family = 'PUBLIC_FUND' THEN TRUE
                        ELSE coalesce(event.event_scope_comparable, FALSE) END AS effective_scope_comparable,
                   p.disclosure_scope_family <> 'PUBLIC_FUND' AS lower_bound
            FROM fact.observed_institution_position p
            JOIN dim.investment_vehicle vehicle ON vehicle.run_id = p.run_id AND vehicle.vehicle_id = p.vehicle_id
            LEFT JOIN manager_names manager ON manager.vehicle_id = p.vehicle_id
            LEFT JOIN scope_events event
              ON event.report_period_end = p.report_period_end AND event.stock_code = p.stock_code
             AND event.vehicle_id = p.vehicle_id AND event.disclosure_scope_family = p.disclosure_scope_family
            WHERE p.run_id = ? AND p.institution_schema_version = ? AND p.report_period_end = ? AND {related_sql}
            ORDER BY p.observed_market_value DESC NULLS LAST, p.stock_code, p.vehicle_id LIMIT ? OFFSET ?
            """,
            [
                release.run_id,
                selected_period,
                selected_period,
                release.run_id,
                release.run_id,
                release.institution_schema_version,
                selected_period,
                normalized_id,
                page_size,
                (page - 1) * page_size,
            ],
        )
        timeline = _fetch_dicts(
            connection,
            f"""
            WITH related_positions AS (
                SELECT p.* FROM fact.observed_institution_position p
                WHERE p.run_id = ? AND p.institution_schema_version = ? AND {related_sql}
            ), managers AS (
                SELECT p.report_period_end, p.institution_class,
                       count(DISTINCT r.party_entity_id) AS manager_count
                FROM related_positions p
                LEFT JOIN bridge.vehicle_party_role r
                  ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id AND r.party_role = 'MANAGER'
                 AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
                 AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
                GROUP BY p.report_period_end, p.institution_class
            )
            SELECT p.report_period_end AS period, p.institution_class AS class_code,
                   p.institution_class AS class_label, any_value(m.manager_count) AS manager_count,
                   count(DISTINCT p.vehicle_id) FILTER (WHERE p.is_count_eligible) AS vehicle_count,
                   CASE WHEN ? = 'MANAGER' THEN NULL ELSE sum(p.observed_market_value) END AS observed_market_value,
                   CASE WHEN ? = 'MANAGER' THEN NULL ELSE sum(p.observed_capital_flow) END AS observed_net_capital_change,
                   NULL::DOUBLE AS ownership_float_ratio,
                   bool_or(p.disclosure_scope_family <> 'PUBLIC_FUND') AS lower_bound,
                   bool_and(CASE WHEN p.disclosure_scope_family = 'PUBLIC_FUND' THEN TRUE
                                 ELSE coalesce(p.scope_comparable, FALSE) END) AS scope_comparable
            FROM related_positions p LEFT JOIN managers m
              ON m.report_period_end = p.report_period_end AND m.institution_class = p.institution_class
            GROUP BY p.report_period_end, p.institution_class ORDER BY p.report_period_end, p.institution_class
            """,
            [
                release.run_id,
                release.institution_schema_version,
                normalized_id,
                entity_kind,
                entity_kind,
            ],
        )
        aliases = _fetch_dicts(
            connection,
            """
            SELECT DISTINCT raw_holder_name, normalized_holder_name FROM dim.holder_alias
            WHERE run_id = ? AND (vehicle_id = ? OR entity_id = ?)
            ORDER BY raw_holder_name
            """,
            [release.run_id, normalized_id, normalized_id],
        )
        summary_rows = _fetch_dicts(
            connection,
            f"""
            WITH positions AS (
                SELECT p.* FROM fact.observed_institution_position p
                WHERE p.run_id = ? AND p.report_period_end = ? AND {related_sql}
            ), amount_base AS (
                SELECT count(DISTINCT stock_code) AS stock_count, count(*) AS position_count,
                       count(DISTINCT vehicle_id) FILTER (WHERE is_count_eligible) AS vehicle_count,
                       sum(observed_market_value) AS observed_market_value
                FROM positions
            ), manager_base AS (
                SELECT count(DISTINCT r.party_entity_id) AS manager_count
                FROM (SELECT DISTINCT run_id, report_period_end, vehicle_id FROM positions) p
                LEFT JOIN bridge.vehicle_party_role r
                  ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id AND r.party_role = 'MANAGER'
                 AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
                 AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
            )
            SELECT amount_base.stock_count, amount_base.position_count, amount_base.vehicle_count,
                   manager_base.manager_count,
                   CASE WHEN ? = 'MANAGER' THEN NULL ELSE amount_base.observed_market_value END AS observed_market_value
            FROM amount_base CROSS JOIN manager_base
            """,
            [release.run_id, selected_period, normalized_id, entity_kind],
        )
        summary = summary_rows[0]
        if entity_kind == "MANAGER":
            summary["observed_market_value"] = None
        summary.update({"observed_shares": None, "ownership_float_ratio": None})
        semantics = holdings[0] if holdings else {}
    return {
        "base_schema_version": release.base_schema_version,
        "institution_schema_version": release.institution_schema_version,
        "run_id": release.run_id,
        "release_status": release.release_status,
        "institution": institution,
        "institution_id": normalized_id,
        "institution_name": institution_name,
        "entity_kind": entity_kind,
        "institution_class": institution_class,
        "institution_subtype": institution_subtype,
        "roles": roles,
        "aliases": aliases,
        "summary": summary,
        "holdings": holdings,
        "current_holdings": holdings,
        "timeline": timeline,
        "disclosure_scope": semantics.get("disclosure_scope"),
        "disclosure_scope_family": semantics.get("disclosure_scope_family"),
        "scope_comparable": semantics.get("effective_scope_comparable", False),
        "observation_status": semantics.get("observation_status", "UNKNOWN"),
        "source_authority": semantics.get("source_authority"),
        "classification_confidence": semantics.get(
            "classification_confidence", institution.get("classification_confidence", "UNCLASSIFIED")
        ),
        "lower_bound": semantics.get("lower_bound", False),
        "positions": _result(
            holdings,
            total,
            page,
            page_size,
            {"period": _serialize(selected_period), "institution_id": normalized_id},
            release=release,
        ).as_dict(),
        "definitions": _definitions(),
    }


def get_stock_institutions(
    config: Any,
    stock_code: str,
    *,
    period: str | date | None = None,
    institution_class: str | None = None,
    subtype: str | None = None,
    disclosure_scope_family: str | None = None,
    quality: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> InstitutionQueryResult:
    """Return a stock header, class composition, timeline, and current positions."""

    requested_stock = _stock_code(stock_code)
    with read_institution_connection(config) as (connection, release):
        selected_period = _period_value(config, period, connection, release)
        page, page_size = _pagination(config, page, page_size)
        resolved_stock = _resolve_stock_code(connection, release, requested_stock)
        where, params = _position_filters(
            selected_period=selected_period,
            institution_class=institution_class,
            subtype=subtype,
            disclosure_scope_family=disclosure_scope_family,
            quality=quality,
            industry=None,
            concept=None,
        )
        where.extend(["p.run_id = ?", "p.institution_schema_version = ?", "p.stock_code = ?"])
        params.extend([release.run_id, release.institution_schema_version, resolved_stock])
        total = int(connection.execute("SELECT count(*) FROM fact.observed_institution_position p WHERE " + " AND ".join(where), params).fetchone()[0])
        items = _fetch_dicts(
            connection,
            """
            WITH manager_names AS (
                SELECT vehicle_id, list_sort(list(DISTINCT party_name)) AS manager_names
                FROM bridge.vehicle_party_role
                WHERE run_id = ? AND party_role = 'MANAGER'
                  AND (effective_from IS NULL OR effective_from <= ?)
                  AND (effective_to IS NULL OR effective_to >= ?)
                GROUP BY vehicle_id
            )
            SELECT 'POSITION:' || cast(p.report_period_end AS VARCHAR) || ':' || p.stock_code || ':' || p.vehicle_id AS position_id,
                   p.*, vehicle.vehicle_name, coalesce(manager.manager_names, []) AS manager_names,
                   CASE WHEN p.disclosure_scope_family = 'COMPANY_TOP10_FLOAT'
                        THEN p.reported_ownership_ratio END AS ownership_float_ratio,
                   p.disclosure_scope_family <> 'PUBLIC_FUND' AS lower_bound
            FROM fact.observed_institution_position p
            JOIN dim.investment_vehicle vehicle ON vehicle.run_id = p.run_id AND vehicle.vehicle_id = p.vehicle_id
            LEFT JOIN manager_names manager ON manager.vehicle_id = p.vehicle_id
            WHERE """
            + " AND ".join(where)
            + " ORDER BY p.observed_market_value DESC NULLS LAST, p.vehicle_id ASC LIMIT ? OFFSET ?",
            [release.run_id, selected_period, selected_period, *params, page_size, (page - 1) * page_size],
        )
        stock_rows = _fetch_dicts(
            connection,
            """
            SELECT stock_code, any_value(stock_name) AS stock_name,
                   any_value(industry_l2_name) AS industry_l2_name,
                   any_value(concept_tags) AS concept_tags
            FROM fact.observed_institution_position
            WHERE run_id = ? AND stock_code = ?
            GROUP BY stock_code
            """,
            [release.run_id, resolved_stock],
        )
        stock_header = stock_rows[0] if stock_rows else {
            "stock_code": resolved_stock,
            "stock_name": None,
            "industry_l2_name": None,
            "concept_tags": None,
        }
        stock_header.update(
            {
                "period": _serialize(selected_period),
                "base_schema_version": release.base_schema_version,
                "institution_schema_version": release.institution_schema_version,
            }
        )
        composition_where, composition_params = _position_filters(
            selected_period=selected_period,
            institution_class=institution_class,
            subtype=subtype,
            disclosure_scope_family=disclosure_scope_family,
            quality=quality,
            industry=None,
            concept=None,
        )
        composition_where.extend(["p.run_id = ?", "p.institution_schema_version = ?", "p.stock_code = ?"])
        composition_params.extend([release.run_id, release.institution_schema_version, resolved_stock])
        composition = _fetch_dicts(
            connection,
            """
            WITH positions AS (
                SELECT p.* FROM fact.observed_institution_position p WHERE """
            + " AND ".join(composition_where)
            + """
            ), manager_base AS (
                SELECT p.institution_class, p.disclosure_scope_family,
                       count(DISTINCT r.party_entity_id) AS manager_count
                FROM (SELECT DISTINCT run_id, report_period_end, vehicle_id,
                             institution_class, disclosure_scope_family FROM positions) p
                LEFT JOIN bridge.vehicle_party_role r
                  ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id AND r.party_role = 'MANAGER'
                 AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
                 AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
                GROUP BY p.institution_class, p.disclosure_scope_family
            )
            SELECT p.institution_class AS class_code, p.institution_class AS class_label,
                   p.disclosure_scope_family, coalesce(any_value(m.manager_count), 0) AS manager_count,
                   count(DISTINCT p.vehicle_id) FILTER (WHERE p.is_count_eligible) AS vehicle_count,
                   count(*) AS position_count, sum(p.observed_market_value) AS observed_market_value,
                   max(mart.ownership_float_ratio) AS ownership_float_ratio,
                   bool_or(p.is_external_institution) AS is_external,
                   bool_or(p.is_employee_internal_capital) AS is_employee_internal,
                   bool_or(p.is_count_eligible) AS count_eligible,
                   p.disclosure_scope_family <> 'PUBLIC_FUND' AS lower_bound
            FROM positions p
            LEFT JOIN manager_base m USING (institution_class, disclosure_scope_family)
            LEFT JOIN mart.stock_institution_period mart
              ON mart.run_id = p.run_id AND mart.report_period_end = p.report_period_end
             AND mart.stock_code = p.stock_code AND mart.institution_class = p.institution_class
             AND mart.disclosure_scope_family = p.disclosure_scope_family
            GROUP BY p.institution_class, p.disclosure_scope_family
            ORDER BY p.institution_class, p.disclosure_scope_family
            """,
            composition_params,
        )
        timeline_where = ["run_id = ?", "institution_schema_version = ?", "stock_code = ?"]
        timeline_params: list[Any] = [release.run_id, release.institution_schema_version, resolved_stock]
        _append_presentation_filters(
            timeline_where,
            timeline_params,
            institution_class,
            disclosure_scope_family,
            quality,
            None,
            None,
            table_alias="",
        )
        if subtype is not None:
            timeline_where.append(
                "EXISTS (SELECT 1 FROM fact.observed_institution_position timeline_position "
                "WHERE timeline_position.run_id = timeline.run_id "
                "AND timeline_position.report_period_end = timeline.report_period_end "
                "AND timeline_position.stock_code = timeline.stock_code "
                "AND timeline_position.disclosure_scope_family = timeline.disclosure_scope_family "
                "AND timeline_position.institution_class = timeline.institution_class "
                "AND timeline_position.institution_subtype = ?)"
            )
            timeline_params.append(_text("subtype", subtype, required=True).upper())
        timeline = _fetch_dicts(
            connection,
            "SELECT timeline.*, timeline.disclosure_scope_family <> 'PUBLIC_FUND' AS lower_bound "
            "FROM presentation.stock_institution_timeline timeline WHERE "
            + " AND ".join(timeline_where)
            + " ORDER BY report_period_end, institution_class, disclosure_scope_family",
            timeline_params,
        )
        external_totals = _stock_position_summary(
            connection, release, selected_period, resolved_stock, "external"
        )
        employee_internal_totals = _stock_position_summary(
            connection, release, selected_period, resolved_stock, "employee_internal"
        )
        excluded_totals = _stock_position_summary(
            connection, release, selected_period, resolved_stock, "excluded"
        )
    return _result(
        items,
        total,
        page,
        page_size,
        {
            "period": _serialize(selected_period),
            "stock_code": resolved_stock,
            "institution_class": institution_class,
            "subtype": subtype,
            "disclosure_scope_family": disclosure_scope_family,
            "quality": quality,
        },
        release=release,
        stock_header=stock_header,
        composition=composition,
        timeline=timeline,
        current_positions=items,
        external_totals=external_totals,
        employee_internal_totals=employee_internal_totals,
        excluded_totals=excluded_totals,
    )


def get_institution_quadrant(
    config: Any,
    *,
    period: str | date | None = None,
    institution_class: str | None = None,
    disclosure_scope_family: str | None = None,
    count_unit: str | None = None,
    min_count: int = 0,
    quality: str | None = None,
    industry: str | None = None,
    concept: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> InstitutionQueryResult:
    """Return stock quadrants with explicit manager or vehicle count semantics."""

    unit = _count_unit(config, count_unit)
    minimum = _minimum_count(min_count)
    with read_institution_connection(config) as (connection, release):
        selected_period = _period_value(config, period, connection, release)
        page, page_size = _pagination(config, page, page_size)
        where = ["run_id = ?", "institution_schema_version = ?", "report_period_end = ?"]
        params: list[Any] = [release.run_id, release.institution_schema_version, selected_period]
        _append_presentation_filters(where, params, institution_class, disclosure_scope_family, quality, industry, concept, table_alias="")
        where.append(f"{unit}_count >= ?")
        params.append(minimum)
        where_sql = " AND ".join(where)
        total = int(connection.execute(f"SELECT count(*) FROM presentation.institution_quadrant WHERE {where_sql}", params).fetchone()[0])
        items = _fetch_dicts(
            connection,
            f"""SELECT quadrant.*,
                       CASE quadrant.disclosure_scope_family
                            WHEN 'PUBLIC_FUND' THEN 'PUBLIC_FUND_PRODUCT_DISCLOSURE'
                            WHEN 'COMPANY_TOP10_TOTAL' THEN 'COMPANY_TOP10_HOLDERS'
                            WHEN 'COMPANY_TOP10_FLOAT' THEN 'COMPANY_TOP10_FLOAT_HOLDERS' END AS disclosure_scope,
                       quadrant.disclosure_scope_family <> 'PUBLIC_FUND' AS lower_bound,
                       CASE WHEN quadrant.classification_quality = 'LOW' THEN 'UNCLASSIFIED'
                            ELSE 'MIXED' END AS classification_confidence,
                       CASE WHEN quadrant.disclosure_scope_family = 'PUBLIC_FUND' OR quadrant.scope_comparable
                            THEN 'OBSERVED' ELSE 'UNKNOWN' END AS observation_status,
                       CASE WHEN quadrant.disclosure_scope_family = 'PUBLIC_FUND'
                            THEN 'V21_PRODUCT_DISCLOSURE' ELSE 'COMPANY_HOLDER_OBSERVATION' END AS source_authority,
                       CASE WHEN quadrant.disclosure_scope_family <> 'PUBLIC_FUND'
                            THEN 'company_scope_has_no_economic_flow' END AS null_reason
                FROM presentation.institution_quadrant quadrant WHERE {where_sql} """
            f"ORDER BY {unit}_count DESC, observed_market_value DESC NULLS LAST, stock_code ASC LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size],
        )
    return _result(
        items,
        total,
        page,
        page_size,
        {
            "period": _serialize(selected_period),
            "institution_class": institution_class,
            "disclosure_scope_family": disclosure_scope_family,
            "count_unit": unit,
            "min_count": minimum,
            "quality": quality,
            "industry": industry,
            "concept": concept,
        },
        release=release,
    )


def get_institution_quality(
    config: Any,
    *,
    page: int = 1,
    page_size: int = 100,
    queue_status: str | None = None,
) -> dict[str, Any]:
    """Return release quality metrics and the visible manual-review queue.

    ``queue_status`` filters the queue page: REVIEW_REQUIRED returns the whole
    queue, QUARANTINED rows with ``queue_reason <> 'UNCLASSIFIED'``, and
    UNCLASSIFIED rows with ``queue_reason = 'UNCLASSIFIED'``.  Queue rows are
    manual-review work items; they are never counted in holdings, amount,
    count, flow, or quadrant statistics.
    """

    with read_institution_connection(config) as (connection, release):
        page, page_size = _pagination(config, page, page_size)
        normalized_queue_status = _resolve_queue_status(queue_status)
        summary = _fetch_dicts(
            connection,
            "SELECT metric, metric_value, detail FROM presentation.institution_quality_summary WHERE run_id = ? ORDER BY metric",
            [release.run_id],
        )
        queue_where = "WHERE run_id = ?"
        queue_params: list[Any] = [release.run_id]
        if normalized_queue_status == "QUARANTINED":
            queue_where += " AND queue_reason <> 'UNCLASSIFIED'"
        elif normalized_queue_status == "UNCLASSIFIED":
            queue_where += " AND queue_reason = 'UNCLASSIFIED'"
        total = int(
            connection.execute(
                f"SELECT count(*) FROM quality.institution_classification_queue {queue_where}",
                queue_params,
            ).fetchone()[0]
        )
        queue = _fetch_dicts(
            connection,
            f"""
            SELECT * FROM quality.institution_classification_queue {queue_where}
            ORDER BY report_period_end DESC NULLS LAST, stock_code, queue_id LIMIT ? OFFSET ?
            """,
            [*queue_params, page_size, (page - 1) * page_size],
        )
        counts = connection.execute(
            """
            SELECT
                (SELECT count(*) FROM fact.observed_institution_position
                 WHERE run_id = ? AND institution_class <> 'UNCLASSIFIED') AS total_classified,
                (SELECT count(*) FROM fact.observed_institution_position
                 WHERE run_id = ? AND is_count_eligible) AS publishable_count,
                (SELECT count(*) FROM quality.institution_classification_queue
                 WHERE run_id = ?) AS review_required_count,
                (SELECT count(*) FROM fact.holder_disclosure_observation
                 WHERE run_id = ? AND institution_class = 'UNCLASSIFIED') AS unclassified_count,
                (SELECT count(*) FROM fact.holder_disclosure_observation
                 WHERE run_id = ? AND is_quarantined) AS quarantined_count,
                (SELECT count(*) FROM audit.institution_dedup_conflict
                 WHERE run_id = ?) AS conflict_count
            """,
            [release.run_id] * 6,
        ).fetchone()
        confidence_summary = _fetch_dicts(
            connection,
            """
            SELECT classification_confidence AS code, classification_confidence AS label,
                   count(*) AS count
            FROM fact.observed_institution_position WHERE run_id = ?
            GROUP BY classification_confidence ORDER BY classification_confidence
            """,
            [release.run_id],
        )
    return {
        "base_schema_version": release.base_schema_version,
        "institution_schema_version": release.institution_schema_version,
        "run_id": release.run_id,
        "release_status": release.release_status,
        "summary": summary,
        "total_classified": int(counts[0]),
        "publishable_count": int(counts[1]),
        "review_required_count": int(counts[2]),
        "unclassified_count": int(counts[3]),
        "quarantined_count": int(counts[4]),
        "conflict_count": int(counts[5]),
        "confidence_summary": confidence_summary,
        "queue": queue,
        "queue_status": normalized_queue_status,
        "queue_semantics": (
            "Queue rows are manual-review work items from "
            "quality.institution_classification_queue; they are not counted in "
            "holdings, amount, count, flow, or quadrant statistics."
        ),
        "classification_queue": _result(
            queue,
            total,
            page,
            page_size,
            {
                "queue_status": normalized_queue_status,
                "counted_in_holdings_statistics": False,
            },
            release=release,
        ).as_dict(),
        "definitions": _definitions(),
    }


def export_institution_view(
    config: Any,
    *,
    view: str,
    period: str | date | None = None,
    institution_class: str | None = None,
    disclosure_scope_family: str | None = None,
    count_unit: str | None = None,
    min_count: int = 0,
    quality: str | None = None,
    industry: str | None = None,
    concept: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> InstitutionQueryResult:
    """Read an export-shaped page; serialization is intentionally left to the caller."""

    if view == "institution":
        return get_institutions(
            config,
            period=period,
            institution_class=institution_class,
            disclosure_scope_family=disclosure_scope_family,
            count_unit=count_unit,
            min_count=min_count,
            quality=quality,
            industry=industry,
            concept=concept,
            page=page,
            page_size=page_size,
        )
    if view == "quadrant":
        return get_institution_quadrant(
            config,
            period=period,
            institution_class=institution_class,
            disclosure_scope_family=disclosure_scope_family,
            count_unit=count_unit,
            min_count=min_count,
            quality=quality,
            industry=industry,
            concept=concept,
            page=page,
            page_size=page_size,
        )
    raise InstitutionQueryValidationError("view must be institution or quadrant")


from .query_common import open_readonly_connection as _qc_open_readonly_connection  # 8h-3: shared skeleton


@contextmanager
def read_institution_connection(config: Any) -> Iterator[tuple[Any, InstitutionRelease]]:
    """Open the sidecar exactly once and only in DuckDB read-only mode."""

    database_path = _database_path(config)
    with _qc_open_readonly_connection(
        database_path,
        error_cls=InstitutionPublishedDataError,
        missing_message=f"Institution sidecar does not exist: {database_path}",
        connect_message="Institution sidecar cannot be opened read-only",
    ) as connection:
        release = _verify_release(connection)
        if isinstance(config, InstitutionConfig) and release.base_sha256 != config.base_sha256:
            raise InstitutionPublishedDataError(
                "Institution sidecar base reference does not match the configured startup hash"
            )
        yield connection, release


def verify_institution_base_hash(config: InstitutionConfig) -> str:
    """Explicitly hash the immutable V2.1 base at build or application startup."""

    try:
        return verify_base_sha256(config)
    except Exception as exc:
        raise InstitutionPublishedDataError("Configured V2.1 base hash is no longer valid") from exc


def _verify_release(connection: Any) -> InstitutionRelease:
    try:
        schema_rows = connection.execute(
            "SELECT run_id, institution_schema_version, base_schema_version FROM meta.institution_schema_version"
        ).fetchall()
        manifest_rows = connection.execute(
            "SELECT run_id, base_schema_version, institution_schema_version, release_status, base_sha256 "
            "FROM meta.institution_run_manifest WHERE status = 'PASSED'"
        ).fetchall()
        reference_rows = connection.execute(
            "SELECT run_id, institution_schema_version, base_schema_version, base_sha256 "
            "FROM meta.base_warehouse_reference"
        ).fetchall()
    except Exception as exc:
        raise InstitutionPublishedDataError("Institution sidecar release metadata is unavailable") from exc
    if len(schema_rows) != 1 or schema_rows[0][1] != INSTITUTION_SCHEMA_VERSION:
        raise InstitutionPublishedDataError("Institution sidecar schema is not a V2.2.0 release")
    if len(manifest_rows) != 1 or len(reference_rows) != 1:
        raise InstitutionPublishedDataError("Institution sidecar must have one passed manifest and one base reference")
    run_id, base_schema_version, institution_schema_version, release_status, base_sha256 = manifest_rows[0]
    reference_run_id, reference_institution_version, reference_base_version, reference_hash = reference_rows[0]
    schema_run_id, schema_institution_version, schema_base_version = schema_rows[0]
    if (
        institution_schema_version != INSTITUTION_SCHEMA_VERSION
        or schema_run_id != run_id
        or schema_institution_version != institution_schema_version
        or schema_base_version != base_schema_version
        or reference_run_id != run_id
        or reference_institution_version != institution_schema_version
        or reference_base_version != base_schema_version
        or reference_hash != base_sha256
    ):
        raise InstitutionPublishedDataError("Institution sidecar manifest/version metadata is inconsistent")
    return InstitutionRelease(str(run_id), str(base_schema_version), str(institution_schema_version), str(release_status), str(base_sha256))


def _position_filters(
    *,
    selected_period: date,
    institution_class: str | None,
    subtype: str | None,
    disclosure_scope_family: str | None,
    quality: str | None,
    industry: str | None,
    concept: str | None,
) -> tuple[list[str], list[Any]]:
    where = ["p.report_period_end = ?"]
    params: list[Any] = [selected_period]
    if institution_class is not None:
        where.append("p.institution_class = ?")
        params.append(_institution_class(institution_class))
    if subtype is not None:
        where.append("p.institution_subtype = ?")
        params.append(_text("subtype", subtype, required=True).upper())
    if disclosure_scope_family is not None:
        where.append("p.disclosure_scope_family = ?")
        params.append(_scope_family(disclosure_scope_family))
    if quality is not None:
        normalized_quality = _resolve_quality_filter(quality)
        if normalized_quality == "PUBLISHABLE":
            where.append("p.is_count_eligible AND p.classification_confidence <> 'UNCLASSIFIED'")
        else:
            where.append("p.classification_confidence = ?")
            params.append(normalized_quality)
    if industry is not None:
        where.append("p.industry_l2_name = ?")
        params.append(_text("industry", industry, required=True))
    if concept is not None:
        where.append(_qc_concept_contains_sql("p.concept_tags"))
        params.append(_text("concept", concept, required=True))
    return where, params


def _append_presentation_filters(
    where: list[str],
    params: list[Any],
    institution_class: str | None,
    disclosure_scope_family: str | None,
    quality: str | None,
    industry: str | None,
    concept: str | None,
    *,
    table_alias: str,
) -> None:
    prefix = f"{table_alias}." if table_alias else ""
    if institution_class is not None:
        where.append(f"{prefix}institution_class = ?")
        params.append(_institution_class(institution_class))
    if disclosure_scope_family is not None:
        where.append(f"{prefix}disclosure_scope_family = ?")
        params.append(_scope_family(disclosure_scope_family))
    if quality is not None:
        normalized_quality = _resolve_quality_filter(quality)
        if normalized_quality == "PUBLISHABLE":
            where.append(f"{prefix}classification_quality IN ('HIGH', 'MEDIUM')")
            where.append(f"{prefix}is_count_eligible")
        else:
            where.append(f"{prefix}classification_quality = ?")
            params.append(normalized_quality)
    if industry is not None:
        where.append(f"{prefix}industry_l2_name = ?")
        params.append(_text("industry", industry, required=True))
    if concept is not None:
        where.append(_qc_concept_contains_sql(f"{prefix}concept_tags"))
        params.append(_text("concept", concept, required=True))


def _period_value(config: Any, value: str | date | None, connection: Any, release: InstitutionRelease) -> date:
    if value is None or value == "":
        row = connection.execute(
            "SELECT max(report_period_end) FROM fact.observed_institution_position WHERE run_id = ? AND institution_schema_version = ?",
            [release.run_id, release.institution_schema_version],
        ).fetchone()
        if row is None or row[0] is None:
            raise InstitutionPublishedDataError("Institution sidecar has no canonical positions")
        return row[0]
    value = _qc_parse_period_value(value, error_cls=InstitutionQueryValidationError, message="period must be an ISO date or YYYYQn")
    allowed = getattr(config, "allowed_period_ends", None)
    if allowed is None and isinstance(config, Mapping):
        allowed = config.get("published_period_ends")
    if allowed is not None:
        allowed_dates = {item if isinstance(item, date) else date.fromisoformat(str(item)) for item in allowed}
        if value not in allowed_dates:
            raise InstitutionQueryValidationError("period is not in the formal institution release")
    return value


def _resolve_stock_code(connection: Any, release: InstitutionRelease, stock_code: str) -> str:
    if not re.fullmatch(r"\d{6}", stock_code):
        return stock_code
    rows = connection.execute(
        """
        SELECT DISTINCT stock_code FROM fact.observed_institution_position
        WHERE run_id = ? AND institution_schema_version = ? AND split_part(stock_code, '.', 1) = ?
        ORDER BY stock_code
        """,
        [release.run_id, release.institution_schema_version, stock_code],
    ).fetchall()
    if len(rows) > 1:
        raise InstitutionQueryValidationError("stock_code matches multiple exchanges; include .SH, .SZ, or .BJ")
    return str(rows[0][0]) if rows else stock_code


from .query_common import resolve_database_path as _qc_resolve_database_path  # 8h-2: centralized in query_common


def _database_path(config: Any) -> Path:
    return _qc_resolve_database_path(
        config,
        keys=("institution_output_db", "output_db"),
        error_cls=InstitutionPublishedDataError,
        missing_message="Institution query config must provide output_db",
    )


from .query_common import config_value as _qc_config_value  # 8h-2: centralized in query_common
from .query_common import resolve_page as _qc_resolve_page


def _pagination(config: Any, page: Any, page_size: Any) -> tuple[int, int]:
    cap = _qc_config_value(config, "api_max_page_size")
    cap = MAX_PAGE_SIZE if cap is None else cap
    return _qc_resolve_page(page, page_size, cap=cap, validation_error=InstitutionQueryValidationError, data_error=InstitutionPublishedDataError)


def _institution_class(value: str) -> str:
    normalized = _text("institution_class", value, required=True).upper()
    if normalized not in INSTITUTION_CLASSES:
        raise InstitutionQueryValidationError("institution_class is not a contract value")
    return normalized


def _scope_family(value: str) -> str:
    normalized = _text("disclosure_scope_family", value, required=True).upper()
    if normalized not in SCOPE_FAMILIES:
        raise InstitutionQueryValidationError(
            "disclosure_scope_family must be PUBLIC_FUND, COMPANY_TOP10_TOTAL, or COMPANY_TOP10_FLOAT"
        )
    return normalized


def _count_unit(config: Any, value: str | None) -> str:
    if value is None:
        value = getattr(config, "count_unit_default", None)
        if value is None and isinstance(config, Mapping):
            value = config.get("count_unit_default", "manager")
        value = value or "manager"
    if not isinstance(value, str) or value not in COUNT_UNITS:
        raise InstitutionQueryValidationError("count_unit must be manager or vehicle")
    return value


from .query_common import minimum_count as _qc_minimum_count  # 8h: centralized in query_common


def _minimum_count(value: Any) -> int:
    return _qc_minimum_count(value, error_cls=InstitutionQueryValidationError, name="min_count")


def _resolve_quality_filter(quality: str | None) -> str | None:
    """Single dispatch/validation point for the authoritative holdings quality filter.

    Both the fact-side (``_position_filters``) and the presentation-side
    (``_append_presentation_filters``) predicates are dispatched through this
    function.  Only PUBLISHABLE and explicit classification_confidence codes
    are authoritative holdings filters; the manual-review queue statuses
    (REVIEW_REQUIRED/QUARANTINED/UNCLASSIFIED) live in
    ``quality.institution_classification_queue`` and are served by the
    institution-quality endpoint via ``queue_status`` instead.
    """

    if quality is None:
        return None
    normalized = _text("quality", quality, required=True).upper()
    if normalized in QUEUE_QUALITY_STATUSES:
        raise InstitutionQueryValidationError(
            f"quality={normalized} is a manual-review queue status, not an authoritative holdings filter; "
            f"use /api/v1/institution-quality?queue_status={normalized} instead"
        )
    if normalized not in AUTHORITATIVE_QUALITY_FILTERS:
        raise InstitutionQueryValidationError(
            "quality must be one of " + ", ".join(AUTHORITATIVE_QUALITY_FILTERS)
        )
    return normalized


def _resolve_queue_status(queue_status: str | None) -> str | None:
    """Validate the manual-review queue filter for the institution-quality endpoint."""

    if queue_status is None:
        return None
    normalized = _text("queue_status", queue_status, required=True).upper()
    if normalized not in QUEUE_QUALITY_STATUSES:
        raise InstitutionQueryValidationError(
            "queue_status must be one of " + ", ".join(QUEUE_QUALITY_STATUSES)
        )
    return normalized


def _stock_code(value: Any) -> str:
    code = _text("stock_code", value, required=True).upper()
    if not re.fullmatch(r"\d{6}(?:\.(?:SH|SZ|BJ))?", code):
        raise InstitutionQueryValidationError("stock_code must be six digits with optional .SH, .SZ, or .BJ")
    return code


from .query_common import make_text_validator as _qc_make_text_validator  # 8h: centralized in query_common
from .query_common import parse_period_value as _qc_parse_period_value

_text = _qc_make_text_validator(InstitutionQueryValidationError, default_max_length=256)


def _search_query(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return _text("query", value, required=True, max_length=128)


def _position_summary(
    connection: Any,
    release: InstitutionRelease,
    period: date,
    category: str,
) -> dict[str, Any]:
    return _aggregate_position_summary(connection, release, period, category, stock_code=None)


def _stock_position_summary(
    connection: Any,
    release: InstitutionRelease,
    period: date,
    stock_code: str,
    category: str,
) -> dict[str, Any]:
    return _aggregate_position_summary(connection, release, period, category, stock_code=stock_code)


def _aggregate_position_summary(
    connection: Any,
    release: InstitutionRelease,
    period: date,
    category: str,
    *,
    stock_code: str | None,
) -> dict[str, Any]:
    if category == "excluded":
        where = [
            "run_id = ?",
            "report_period_end = ?",
            "institution_class IN ('NOMINEE_CHANNEL', 'UNCLASSIFIED')",
        ]
        params: list[Any] = [release.run_id, period]
        if stock_code is not None:
            where.append("stock_code = ?")
            params.append(stock_code)
        row = connection.execute(
            "SELECT count(*) FROM fact.holder_disclosure_observation WHERE " + " AND ".join(where),
            params,
        ).fetchone()
        return {
            "manager_count": 0,
            "vehicle_count": 0,
            "stock_count": 0,
            "position_count": int(row[0]),
            "observed_shares": None,
            "observed_market_value": None,
            "ownership_float_ratio": None,
            "lower_bound": True,
        }

    conditions = {
        "external": "p.is_external_institution AND p.is_count_eligible",
        "employee_internal": "p.is_employee_internal_capital AND p.is_count_eligible",
    }
    if category not in conditions:
        raise InstitutionPublishedDataError("Unsupported institution summary category")
    where = [
        "p.run_id = ?",
        "p.institution_schema_version = ?",
        "p.report_period_end = ?",
        conditions[category],
    ]
    params = [release.run_id, release.institution_schema_version, period]
    if stock_code is not None:
        where.append("p.stock_code = ?")
        params.append(stock_code)
    row = connection.execute(
        """
        WITH positions AS (
            SELECT p.* FROM fact.observed_institution_position p WHERE """
        + " AND ".join(where)
        + """
        ), amount_base AS (
            SELECT count(DISTINCT stock_code) AS stock_count, count(*) AS position_count,
                   count(DISTINCT vehicle_id) AS vehicle_count, sum(observed_shares) AS observed_shares,
                   sum(observed_market_value) AS observed_market_value,
                   coalesce(bool_or(disclosure_scope_family <> 'PUBLIC_FUND'), FALSE) AS lower_bound
            FROM positions
        ), manager_base AS (
            SELECT count(DISTINCT r.party_entity_id) AS manager_count
            FROM (SELECT DISTINCT run_id, report_period_end, vehicle_id FROM positions) p
            LEFT JOIN bridge.vehicle_party_role r
              ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id AND r.party_role = 'MANAGER'
             AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
             AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
        )
        SELECT manager_base.manager_count, amount_base.vehicle_count, amount_base.stock_count,
               amount_base.position_count, amount_base.observed_shares, amount_base.observed_market_value,
               NULL::DOUBLE AS ownership_float_ratio, amount_base.lower_bound
        FROM amount_base CROSS JOIN manager_base
        """,
        params,
    ).fetchone()
    names = (
        "manager_count",
        "vehicle_count",
        "stock_count",
        "position_count",
        "observed_shares",
        "observed_market_value",
        "ownership_float_ratio",
        "lower_bound",
    )
    return {name: _serialize(value) for name, value in zip(names, row, strict=True)}


def _result(
    items: list[dict[str, Any]],
    total: int,
    page: int,
    page_size: int,
    applied_filters: dict[str, Any],
    *,
    release: InstitutionRelease,
    stock_header: dict[str, Any] | None = None,
    composition: list[dict[str, Any]] | None = None,
    timeline: list[dict[str, Any]] | None = None,
    current_positions: list[dict[str, Any]] | None = None,
    external_totals: dict[str, Any] | None = None,
    employee_internal_totals: dict[str, Any] | None = None,
    excluded_totals: dict[str, Any] | None = None,
) -> InstitutionQueryResult:
    return InstitutionQueryResult(
        items,
        total,
        page,
        page_size,
        _definitions(),
        applied_filters,
        release.base_schema_version,
        release.institution_schema_version,
        release.run_id,
        release.release_status,
        stock_header,
        composition,
        timeline,
        current_positions,
        external_totals,
        employee_internal_totals,
        excluded_totals,
    )


def _definitions() -> dict[str, str]:
    return {
        "base_schema_version": "Authoritative V2.1 public-fund warehouse schema version.",
        "institution_schema_version": "Additive V2.2 institution sidecar schema version.",
        "vehicle_count": "Distinct eligible canonical investment vehicles; never a manager count.",
        "manager_count": "Distinct effective MANAGER relationships on eligible held vehicles; amounts remain vehicle-grain.",
        "COMPANY_TOP10_TOTAL": "Total-holder endpoint evidence; lower-bound scope and comparable only within this endpoint family.",
        "COMPANY_TOP10_FLOAT": "Floating-holder endpoint evidence; lower-bound scope and comparable only within this endpoint family.",
        "position_action": "Economic action; top-ten scope entry/exit does not prove NEW or EXIT.",
        "scope_event": "Independent company disclosure-scope event; not an economic position action.",
        "net_breadth": "Authoritative V2.1 product net breadth for PUBLIC_FUND; null for company top-ten scopes.",
        "observed_net_capital_change": "Authoritative observable V2.1 capital flow for PUBLIC_FUND; null for company top-ten scopes.",
        "ownership_float_ratio": "Ownership ratio only when the source denominator is circulating/floating shares.",
        "entered_scope_vehicle_count": "Vehicles entering one comparable company endpoint scope; not capital flow.",
        "exited_scope_vehicle_count": "Vehicles leaving one comparable company endpoint scope; not capital flow or economic exit.",
        "classification_confidence": "Exact registry, exact alias, deterministic rule, manual verification, or unresolved classification evidence.",
    }


from .query_common import concept_contains_sql as _qc_concept_contains_sql  # 8h: centralized
from .query_common import fetch_dicts as _fetch_dicts, serialize_value as _serialize
