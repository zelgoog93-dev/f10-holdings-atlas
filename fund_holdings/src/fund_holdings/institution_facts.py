"""Company evidence, dimensions and scope events (step 8j)."""

from __future__ import annotations

from datetime import date, datetime, timezone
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
from .institutions import InstitutionSubtype, InstitutionTopClass, TRUTH_TABLE
from .periods import quarter_ends as _grid_quarter_ends
from .dbutil import relation_accessible as _relation_exists, relation_columns as _db_relation_columns
from .fileutil import write_json_atomic as _fu_write_json_atomic, write_parquet_atomic as _fu_write_parquet_atomic
from .timeutil import new_run_id as _tu_new_run_id, now_utc as _now_utc, safe_run_id as _safe_run_id
from .holder_names import normalize_holder_name as _canonical_normalize_holder_name
from .institution_ddl import COMPANY_SOURCE_AUTHORITY, PUBLIC_SOURCE_AUTHORITY

def _materialize_company_evidence(
    connection: duckdb.DuckDBPyConnection,
    *,
    config: InstitutionConfig,
    run_id: str,
) -> None:
    connection.execute(
        f"""
        INSERT INTO fact.holder_disclosure_observation
        SELECT n.run_id, '{INSTITUTION_SCHEMA_VERSION}',
               'OBS:' || source_file || ':' || source_row_id, report_period_end, stock_code, stock_name, industry_l2_name, concept_tags,
               coalesce(raw_holder_name, ''), normalized_holder_name, holder_type, source_endpoint,
               disclosure_scope, disclosure_scope_family, request_period_end, provider_returned_period_end,
               announcement_date, announcement_version, source_row_id, source_page_path,
               source_page_response_sha256, source_page_file_sha256, original_unit, observed_shares,
               observed_market_value, reported_ownership_ratio, ratio_denominator_definition, pagination_complete,
               request_period_matched, latest_valid, unit_status, denominator_status,
               CASE WHEN t.institution_class = 'PUBLIC_FUND'
                    THEN coalesce(nullif(trim(public_fund_product_id), ''), nullif(trim(vehicle_id), ''))
                    ELSE vehicle_id END,
               CASE WHEN t.institution_class = 'PUBLIC_FUND'
                    THEN coalesce(nullif(trim(public_fund_product_id), ''), nullif(trim(vehicle_id), ''))
                    ELSE entity_id END,
               account_id, accounts_disjoint, t.institution_class, n.institution_subtype,
               classification_confidence, classifier_rule_version, manual_review_status,
                CASE WHEN forced_quarantine THEN TRUE
                    WHEN report_period_end IS NULL OR report_period_end < DATE '{config.comparison_baseline.isoformat()}'
                              OR report_period_end > DATE '{config.formal_max_period_end.isoformat()}' THEN TRUE
                    WHEN stock_code IS NULL OR NOT regexp_matches(stock_code, '^[0-9]{{6}}\\.(SH|SZ|BJ)$') THEN TRUE
                    WHEN raw_holder_name IS NULL OR trim(raw_holder_name) = '' THEN TRUE
                    WHEN t.institution_class = 'PUBLIC_FUND'
                         AND coalesce(nullif(trim(public_fund_product_id), ''), nullif(trim(vehicle_id), '')) IS NULL THEN TRUE
                    WHEN t.institution_class = 'PUBLIC_FUND' AND NOT EXISTS (
                         SELECT 1 FROM staging.v21_public_source public_source
                         WHERE public_source.product_id = coalesce(nullif(trim(public_fund_product_id), ''), nullif(trim(vehicle_id), ''))
                    ) THEN TRUE
                    WHEN t.institution_class <> 'PUBLIC_FUND' AND (vehicle_id IS NULL OR trim(vehicle_id) = '') THEN TRUE
                     WHEN NOT pagination_complete THEN TRUE
                     WHEN NOT request_period_matched THEN TRUE
                     WHEN unit_status <> 'CLEAR' OR denominator_status <> 'CLEAR' THEN TRUE
                     WHEN NOT latest_valid THEN TRUE
                     WHEN NOT EXISTS (
                          SELECT 1
                          FROM staging.institution_holder_coverage coverage
                          WHERE coverage.run_id = n.run_id
                            AND coverage.stock_code = n.stock_code
                            AND coverage.requested_period = n.report_period_end
                            AND lower(trim(coverage.source_endpoint)) = lower(trim(n.source_endpoint))
                            AND coverage.disclosure_scope = n.disclosure_scope
                            AND coverage.disclosure_scope_family = n.disclosure_scope_family
                            AND coverage.provider_returned_period = coverage.requested_period
                            AND coverage.status = 'COMPLETE'
                            AND coverage.pagination_complete IS TRUE
                            AND coverage.request_period_matched IS TRUE
                            AND coverage.latest_valid IS TRUE
                            AND coverage.unit_status = 'CLEAR'
                            AND coverage.denominator_status = 'CLEAR'
                     ) THEN TRUE ELSE FALSE END,
               CASE WHEN forced_quarantine THEN coalesce(source_quarantine_reason, 'NORMALIZATION_QUARANTINE')
                    WHEN report_period_end IS NULL OR report_period_end < DATE '{config.comparison_baseline.isoformat()}'
                              OR report_period_end > DATE '{config.formal_max_period_end.isoformat()}' THEN 'OUTSIDE_FORMAL_PERIOD'
                    WHEN stock_code IS NULL OR NOT regexp_matches(stock_code, '^[0-9]{{6}}\\.(SH|SZ|BJ)$') THEN 'INVALID_STOCK_CODE'
                    WHEN raw_holder_name IS NULL OR trim(raw_holder_name) = '' THEN 'MISSING_HOLDER_NAME'
                    WHEN t.institution_class = 'PUBLIC_FUND'
                         AND coalesce(nullif(trim(public_fund_product_id), ''), nullif(trim(vehicle_id), '')) IS NULL THEN 'UNRESOLVED_PUBLIC_FUND_PRODUCT'
                    WHEN t.institution_class = 'PUBLIC_FUND' AND NOT EXISTS (
                         SELECT 1 FROM staging.v21_public_source public_source
                         WHERE public_source.product_id = coalesce(nullif(trim(public_fund_product_id), ''), nullif(trim(vehicle_id), ''))
                    ) THEN 'PUBLIC_FUND_PRODUCT_NOT_IN_V21'
                    WHEN t.institution_class <> 'PUBLIC_FUND' AND (vehicle_id IS NULL OR trim(vehicle_id) = '') THEN 'UNRESOLVED_VEHICLE'
                     WHEN NOT pagination_complete THEN 'PAGINATION_INCOMPLETE_OR_MISSING'
                     WHEN NOT request_period_matched THEN 'REQUEST_PROVIDER_PERIOD_MISMATCH'
                     WHEN unit_status <> 'CLEAR' OR denominator_status <> 'CLEAR' THEN 'UNIT_OR_DENOMINATOR_AMBIGUITY'
                     WHEN NOT latest_valid THEN 'INVALID_OR_SUPERSEDED_SOURCE_VERSION'
                     WHEN NOT EXISTS (
                          SELECT 1
                          FROM staging.institution_holder_coverage coverage
                          WHERE coverage.run_id = n.run_id
                            AND coverage.stock_code = n.stock_code
                            AND coverage.requested_period = n.report_period_end
                            AND lower(trim(coverage.source_endpoint)) = lower(trim(n.source_endpoint))
                            AND coverage.disclosure_scope = n.disclosure_scope
                            AND coverage.disclosure_scope_family = n.disclosure_scope_family
                            AND coverage.provider_returned_period = coverage.requested_period
                            AND coverage.status = 'COMPLETE'
                            AND coverage.pagination_complete IS TRUE
                            AND coverage.request_period_matched IS TRUE
                            AND coverage.latest_valid IS TRUE
                            AND coverage.unit_status = 'CLEAR'
                            AND coverage.denominator_status = 'CLEAR'
                     ) THEN 'MISSING_COMPLETE_COVERAGE_PROOF' END
        FROM staging.company_normalized n
        JOIN staging.institution_taxonomy t ON t.institution_subtype = n.institution_subtype
        """
    )
    connection.execute(
        """
        CREATE TABLE staging.company_publishable AS
        SELECT * FROM fact.holder_disclosure_observation
        WHERE run_id = ? AND NOT is_quarantined AND institution_class <> 'PUBLIC_FUND'
          AND institution_class IN ('SOCIAL_PENSION', 'BANK_INSURANCE', 'PRIVATE_FUND', 'EMPLOYEE_INTERNAL', 'OTHER_PROFESSIONAL')
        """,
        [run_id],
    )
    connection.execute(
        """
        CREATE TABLE staging.company_scope_choice AS
        SELECT * EXCLUDE (scope_rank) FROM (
            SELECT report_period_end, stock_code, vehicle_id, source_endpoint,
                   disclosure_scope, disclosure_scope_family,
                   row_number() OVER (
                       PARTITION BY report_period_end, stock_code, vehicle_id
                       ORDER BY CASE disclosure_scope_family
                                    WHEN 'COMPANY_TOP10_TOTAL' THEN 0
                                    WHEN 'COMPANY_TOP10_FLOAT' THEN 1
                                    ELSE 2 END,
                                announcement_date DESC NULLS LAST, source_endpoint
                   ) AS scope_rank
            FROM (
                SELECT report_period_end, stock_code, vehicle_id, source_endpoint,
                       disclosure_scope, disclosure_scope_family,
                       max(announcement_date) AS announcement_date
                FROM staging.company_publishable
                GROUP BY report_period_end, stock_code, vehicle_id, source_endpoint,
                         disclosure_scope, disclosure_scope_family
            ) scope_versions
        ) WHERE scope_rank = 1
        """
    )
    connection.execute(
        """
        CREATE TABLE staging.company_evidence_dedup AS
        SELECT evidence.*, row_number() OVER (
            PARTITION BY evidence.report_period_end, evidence.stock_code, evidence.vehicle_id,
                         coalesce(evidence.account_id, evidence.normalized_holder_name, evidence.raw_holder_name),
                         evidence.observed_shares, evidence.observed_market_value,
                         coalesce(evidence.announcement_version, '')
            ORDER BY evidence.announcement_date DESC NULLS LAST,
                     evidence.source_endpoint ASC, evidence.holder_observation_id ASC
        ) AS evidence_rank
        FROM staging.company_publishable evidence
        JOIN staging.company_scope_choice choice
          ON choice.report_period_end = evidence.report_period_end
         AND choice.stock_code = evidence.stock_code AND choice.vehicle_id = evidence.vehicle_id
         AND choice.source_endpoint = evidence.source_endpoint
         AND choice.disclosure_scope = evidence.disclosure_scope
         AND choice.disclosure_scope_family = evidence.disclosure_scope_family
        """
    )
    connection.execute(
        """
        CREATE TABLE staging.company_account_choice AS
        SELECT * EXCLUDE (account_rank) FROM (
            SELECT *, row_number() OVER (
                PARTITION BY report_period_end, stock_code, vehicle_id, coalesce(account_id, holder_observation_id)
                ORDER BY announcement_date DESC NULLS LAST, source_endpoint ASC, holder_observation_id ASC
            ) AS account_rank
            FROM staging.company_evidence_dedup WHERE evidence_rank = 1
        ) WHERE account_rank = 1
        """
    )
    connection.execute(
        """
        CREATE TABLE staging.company_position_aggregate AS
        SELECT report_period_end, stock_code, any_value(stock_name) AS stock_name,
               any_value(vehicle_id) AS vehicle_id, coalesce(any_value(entity_id), any_value(vehicle_id)) AS entity_id,
               any_value(institution_class) AS institution_class, any_value(institution_subtype) AS institution_subtype,
               any_value(disclosure_scope) AS disclosure_scope, any_value(disclosure_scope_family) AS disclosure_scope_family,
               any_value(industry_l2_name) AS industry_l2_name, any_value(concept_tags) AS concept_tags,
               sum(observed_shares) AS observed_shares, sum(observed_market_value) AS observed_market_value,
               sum(reported_ownership_ratio) AS reported_ownership_ratio, count(*) AS source_observation_count,
               any_value(holder_observation_id) AS primary_holder_observation_id,
               any_value(classification_confidence) AS classification_confidence,
               any_value(classifier_rule_version) AS classifier_rule_version,
               any_value(manual_review_status) AS manual_review_status,
               count(*) AS account_count, bool_or(account_id IS NULL OR trim(account_id) = '') AS has_missing_account,
               bool_and(coalesce(accounts_disjoint, FALSE)) AS accounts_disjoint
        FROM staging.company_account_choice
        GROUP BY report_period_end, stock_code, vehicle_id
        """
    )
    connection.execute(
        f"""
        INSERT INTO fact.observed_institution_position
        SELECT ?, ?, report_period_end, stock_code, stock_name, industry_l2_name, concept_tags, vehicle_id, entity_id,
               t.institution_class, a.institution_subtype, NULL, NULL, observed_shares, observed_market_value,
               reported_ownership_ratio, disclosure_scope, disclosure_scope_family, NULL, 'OBSERVED',
               '{COMPANY_SOURCE_AUTHORITY}', source_observation_count, primary_holder_observation_id, 'UNKNOWN', NULL,
               NULL, 'company_top10_scope_only', classification_confidence, classifier_rule_version,
               manual_review_status, t.is_count_eligible, t.is_external_institution,
               t.is_long_term_capital, t.is_active_secondary_market, t.is_employee_internal_capital
        FROM staging.company_position_aggregate a
        JOIN staging.institution_taxonomy t ON t.institution_subtype = a.institution_subtype
        WHERE account_count = 1 OR (NOT has_missing_account AND accounts_disjoint)
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION],
    )
    connection.execute(
        """
        INSERT INTO audit.institution_dedup_conflict
        SELECT ?, ?, 'DEDUP:PUBLIC:' || holder_observation_id, report_period_end, stock_code, vehicle_id,
               holder_observation_id, 'PUBLIC_FUND_V21_AUTHORITY', ?,
               'Company-side public-fund observation retained only as evidence.'
        FROM fact.holder_disclosure_observation
        WHERE run_id = ? AND institution_class = 'PUBLIC_FUND'
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, PUBLIC_SOURCE_AUTHORITY, run_id],
    )
    connection.execute(
        """
        INSERT INTO audit.institution_dedup_conflict
        SELECT ?, ?, 'DEDUP:SCOPE:' || evidence.holder_observation_id,
               evidence.report_period_end, evidence.stock_code, evidence.vehicle_id,
               evidence.holder_observation_id, 'TOTAL_FLOATING_OR_SOURCE_DUPLICATE', ?,
               'Non-selected endpoint evidence remains linked to the economic position and is not summed.'
        FROM staging.company_publishable evidence
        LEFT JOIN staging.company_scope_choice choice
          ON choice.report_period_end = evidence.report_period_end
         AND choice.stock_code = evidence.stock_code AND choice.vehicle_id = evidence.vehicle_id
         AND choice.source_endpoint = evidence.source_endpoint
         AND choice.disclosure_scope = evidence.disclosure_scope
         AND choice.disclosure_scope_family = evidence.disclosure_scope_family
        WHERE choice.vehicle_id IS NULL
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, COMPANY_SOURCE_AUTHORITY],
    )
    connection.execute(
        """
        INSERT INTO audit.institution_dedup_conflict
        SELECT ?, ?, 'DEDUP:EVIDENCE:' || holder_observation_id, report_period_end, stock_code, vehicle_id,
               holder_observation_id, 'TOTAL_FLOATING_OR_SOURCE_DUPLICATE', ?,
               'Losing identical company-holder evidence remains attached to the canonical position.'
        FROM staging.company_evidence_dedup
        WHERE evidence_rank > 1
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, COMPANY_SOURCE_AUTHORITY],
    )
    connection.execute(
        """
        INSERT INTO audit.institution_dedup_conflict
        SELECT ?, ?, 'DEDUP:ACCOUNT:' || primary_holder_observation_id, report_period_end, stock_code, vehicle_id,
               primary_holder_observation_id, 'AMBIGUOUS_DUPLICATE_ACCOUNT', ?,
               'Multiple accounts without stable, disjoint account evidence were quarantined from canonical positions.'
        FROM staging.company_position_aggregate
        WHERE account_count > 1 AND (has_missing_account OR NOT accounts_disjoint)
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, COMPANY_SOURCE_AUTHORITY],
    )
    connection.execute(
        """
        INSERT INTO quality.institution_classification_queue
        SELECT ?, ?, 'QUEUE:' || holder_observation_id, holder_observation_id, raw_holder_name, normalized_holder_name,
               report_period_end, stock_code,
               CASE WHEN is_quarantined THEN coalesce(quarantine_reason, 'QUARANTINED') ELSE 'UNCLASSIFIED' END,
               institution_class, classification_confidence, manual_review_status, source_endpoint
        FROM fact.holder_disclosure_observation
        WHERE run_id = ? AND (institution_class = 'UNCLASSIFIED' OR is_quarantined)
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, run_id],
    )



def _materialize_dimensions(connection: duckdb.DuckDBPyConnection, *, run_id: str) -> None:
    connection.execute(
        """
        INSERT INTO dim.investment_vehicle
        SELECT run_id, institution_schema_version, vehicle_id, entity_id, vehicle_name,
               lower(vehicle_name), institution_class, institution_subtype, is_external_institution,
               is_long_term_capital, is_active_secondary_market, is_employee_internal_capital,
               is_count_eligible, classification_confidence, classifier_rule_version,
               manual_review_status, NULL, NULL, source_authority
        FROM (
            SELECT p.*, s.product_name, h.normalized_holder_name, h.raw_holder_name
                   ,coalesce(s.product_name, h.normalized_holder_name, h.raw_holder_name, p.vehicle_id) AS vehicle_name
                   ,row_number() OVER (
                       PARTITION BY p.run_id, p.vehicle_id
                       ORDER BY CASE WHEN p.source_authority = 'V21_PRODUCT_DISCLOSURE' THEN 0 ELSE 1 END,
                                p.report_period_end DESC, p.stock_code
                   ) AS vehicle_rank
            FROM fact.observed_institution_position p
            LEFT JOIN staging.v21_public_product s ON p.vehicle_id = s.product_id
            LEFT JOIN fact.holder_disclosure_observation h
              ON h.run_id = p.run_id AND h.holder_observation_id = p.primary_holder_observation_id
            WHERE p.run_id = ?
        ) vehicles
        WHERE vehicle_rank = 1
        """,
        [run_id],
    )
    connection.execute(
        """
        INSERT INTO dim.holder_alias
        SELECT ?, ?, 'ALIAS:' || holder_observation_id, raw_holder_name, normalized_holder_name, entity_id, vehicle_id,
               classifier_rule_version, NULL, NULL, source_endpoint, classification_confidence, manual_review_status
        FROM fact.holder_disclosure_observation WHERE run_id = ?
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, run_id],
    )
    connection.execute(
        """
        INSERT INTO bridge.vehicle_party_role
        SELECT DISTINCT p.run_id, p.institution_schema_version, p.vehicle_id, p.entity_id,
               coalesce(s.product_name, h.normalized_holder_name, h.raw_holder_name, p.entity_id), 'BENEFICIAL_OWNER', NULL, NULL, p.source_authority,
               p.classification_confidence, p.manual_review_status
        FROM fact.observed_institution_position p
        LEFT JOIN staging.v21_public_product s ON p.vehicle_id = s.product_id
        LEFT JOIN fact.holder_disclosure_observation h
          ON h.run_id = p.run_id AND h.holder_observation_id = p.primary_holder_observation_id
        WHERE p.run_id = ?
        """,
        [run_id],
    )
    connection.execute(
        """
        INSERT INTO bridge.vehicle_party_role
        SELECT DISTINCT p.run_id, p.institution_schema_version, p.vehicle_id,
               coalesce(nullif(trim(n.manager_id), ''), 'MANAGER:' || lower(trim(n.manager_name))),
               n.manager_name, 'MANAGER', n.report_period_end, n.report_period_end, p.source_authority,
               p.classification_confidence, p.manual_review_status
        FROM fact.observed_institution_position p
        JOIN staging.company_normalized n ON n.run_id = p.run_id AND n.vehicle_id = p.vehicle_id
         AND n.report_period_end = p.report_period_end AND n.stock_code = p.stock_code
        WHERE p.run_id = ? AND p.source_authority = ? AND NOT n.forced_quarantine
          AND nullif(trim(n.manager_name), '') IS NOT NULL
        """,
        [run_id, COMPANY_SOURCE_AUTHORITY],
    )
    connection.execute(
        """
        INSERT INTO bridge.vehicle_party_role
        SELECT DISTINCT p.run_id, p.institution_schema_version, p.vehicle_id,
               'MANAGER:' || lower(trim(s.manager_name)), s.manager_name, 'MANAGER', NULL, NULL,
               p.source_authority, 'EXACT_REGISTRY', 'NOT_REQUIRED'
        FROM fact.observed_institution_position p
        JOIN staging.v21_public_product s ON p.vehicle_id = s.product_id
        WHERE p.run_id = ? AND nullif(trim(s.manager_name), '') IS NOT NULL
          AND lower(trim(s.manager_name)) <> lower(trim(p.vehicle_id))
        """,
        [run_id],
    )
    connection.execute(
        """
        INSERT INTO dim.institution_entity
        SELECT run_id, institution_schema_version, entity_id, entity_name, lower(entity_name), 'CAPITAL_OWNER',
               institution_class, institution_subtype, is_external_institution, is_long_term_capital,
               is_active_secondary_market, is_employee_internal_capital, classification_confidence,
               classifier_rule_version, manual_review_status, NULL, NULL, source_authority
        FROM (
            SELECT p.*, coalesce(s.product_name, h.normalized_holder_name, h.raw_holder_name, p.entity_id) AS entity_name,
                   row_number() OVER (
                       PARTITION BY p.run_id, p.entity_id
                       ORDER BY CASE WHEN p.source_authority = 'V21_PRODUCT_DISCLOSURE' THEN 0 ELSE 1 END,
                                p.report_period_end DESC, p.stock_code
                   ) AS entity_rank
            FROM fact.observed_institution_position p
            LEFT JOIN staging.v21_public_product s ON p.entity_id = s.product_id
            LEFT JOIN fact.holder_disclosure_observation h
              ON h.run_id = p.run_id AND h.holder_observation_id = p.primary_holder_observation_id
            WHERE p.run_id = ?
        ) entities
        WHERE entity_rank = 1
        """,
        [run_id],
    )
    connection.execute(
        """
        INSERT INTO dim.institution_entity
        SELECT r.run_id, r.institution_schema_version, r.party_entity_id, any_value(r.party_name),
               lower(any_value(r.party_name)), 'MANAGER', 'UNCLASSIFIED', 'UNKNOWN', FALSE, FALSE, FALSE, FALSE,
               any_value(r.classification_confidence), 'vehicle_party_role', any_value(r.manual_review_status),
               NULL, NULL, any_value(r.evidence_source)
        FROM bridge.vehicle_party_role r
        WHERE r.run_id = ? AND r.party_role = 'MANAGER'
          AND NOT EXISTS (
              SELECT 1 FROM dim.institution_entity e WHERE e.run_id = r.run_id AND e.entity_id = r.party_entity_id
          )
        GROUP BY r.run_id, r.institution_schema_version, r.party_entity_id
        """,
        [run_id],
    )
    connection.execute(
        """
        INSERT INTO audit.institution_classification_evidence
        SELECT ?, ?, 'CLASS:PUBLIC:' || product_id, product_id, product_id,
               product_name, lower(product_name), 'PUBLIC_FUND', institution_subtype,
               subtype_classification_confidence, 'v21_product_authority', 'NOT_REQUIRED', NULL, NULL, ?,
               'Exact V2.1 product identity; public-fund subtype is a deterministic metadata/name rule.'
        FROM staging.v21_public_product
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, PUBLIC_SOURCE_AUTHORITY],
    )
    connection.execute(
        """
        INSERT INTO audit.institution_classification_evidence
        SELECT ?, ?, 'CLASS:OBS:' || holder_observation_id, entity_id, vehicle_id, raw_holder_name,
               normalized_holder_name, institution_class, institution_subtype, classification_confidence,
               classifier_rule_version, manual_review_status, NULL, NULL, source_endpoint,
               'Normalized company-holder classification evidence.'
        FROM fact.holder_disclosure_observation WHERE run_id = ?
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, run_id],
    )



def _materialize_scope_events(
    connection: duckdb.DuckDBPyConnection,
    *,
    config: InstitutionConfig,
    run_id: str,
) -> None:
    connection.execute(
        "CREATE TABLE staging.formal_period_pair (previous_report_period_end DATE, report_period_end DATE)"
    )
    formal_periods = _formal_quarter_ends(config.comparison_baseline, config.formal_max_period_end)
    connection.executemany(
        "INSERT INTO staging.formal_period_pair VALUES (?, ?)",
        list(zip(formal_periods, formal_periods[1:])),
    )
    connection.execute(
        """
        CREATE TABLE staging.company_scope_coverage AS
        SELECT requested_period AS report_period_end, stock_code, source_endpoint, disclosure_scope,
               disclosure_scope_family,
               count(*) = 1 AND coalesce(bool_and(
                   status = 'COMPLETE'
                   AND pagination_complete IS TRUE
                   AND request_period_matched IS TRUE
                   AND latest_valid IS TRUE
                   AND unit_status = 'CLEAR'
                   AND denominator_status = 'CLEAR'
                   AND provider_returned_period = requested_period
                   AND row_count > 0
               ), FALSE) AS snapshot_comparable,
               string_agg(DISTINCT status, ',' ORDER BY status) AS coverage_status
        FROM staging.institution_holder_coverage
        WHERE run_id = ?
        GROUP BY requested_period, stock_code, source_endpoint, disclosure_scope, disclosure_scope_family
        """,
        [run_id],
    )
    connection.execute(
        """
        CREATE TABLE staging.company_scope_vehicle AS
        SELECT DISTINCT report_period_end, stock_code, source_endpoint, disclosure_scope,
               disclosure_scope_family, vehicle_id
        FROM fact.holder_disclosure_observation
        WHERE run_id = ? AND NOT is_quarantined AND vehicle_id IS NOT NULL
          AND disclosure_scope_family IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')
        """,
        [run_id],
    )
    connection.execute(
        """
        INSERT INTO fact.institution_scope_event
        WITH vehicle_universe AS (
            SELECT DISTINCT pair.report_period_end, pair.previous_report_period_end,
                   vehicle.stock_code, vehicle.source_endpoint, vehicle.disclosure_scope,
                   vehicle.disclosure_scope_family, vehicle.vehicle_id
            FROM staging.formal_period_pair pair
            JOIN staging.company_scope_vehicle vehicle
              ON vehicle.report_period_end IN (pair.previous_report_period_end, pair.report_period_end)
        ), event_base AS (
            SELECT universe.*,
                   previous_vehicle.vehicle_id IS NOT NULL AS was_observed,
                   current_vehicle.vehicle_id IS NOT NULL AS is_observed,
                   coalesce(previous_coverage.snapshot_comparable, FALSE) AS previous_comparable,
                   coalesce(current_coverage.snapshot_comparable, FALSE) AS current_comparable
            FROM vehicle_universe universe
            LEFT JOIN staging.company_scope_vehicle previous_vehicle
              ON previous_vehicle.report_period_end = universe.previous_report_period_end
             AND previous_vehicle.stock_code = universe.stock_code
             AND previous_vehicle.source_endpoint = universe.source_endpoint
             AND previous_vehicle.disclosure_scope = universe.disclosure_scope
             AND previous_vehicle.disclosure_scope_family = universe.disclosure_scope_family
             AND previous_vehicle.vehicle_id = universe.vehicle_id
            LEFT JOIN staging.company_scope_vehicle current_vehicle
              ON current_vehicle.report_period_end = universe.report_period_end
             AND current_vehicle.stock_code = universe.stock_code
             AND current_vehicle.source_endpoint = universe.source_endpoint
             AND current_vehicle.disclosure_scope = universe.disclosure_scope
             AND current_vehicle.disclosure_scope_family = universe.disclosure_scope_family
             AND current_vehicle.vehicle_id = universe.vehicle_id
            LEFT JOIN staging.company_scope_coverage previous_coverage
              ON previous_coverage.report_period_end = universe.previous_report_period_end
             AND previous_coverage.stock_code = universe.stock_code
             AND previous_coverage.source_endpoint = universe.source_endpoint
             AND previous_coverage.disclosure_scope = universe.disclosure_scope
             AND previous_coverage.disclosure_scope_family = universe.disclosure_scope_family
            LEFT JOIN staging.company_scope_coverage current_coverage
              ON current_coverage.report_period_end = universe.report_period_end
             AND current_coverage.stock_code = universe.stock_code
             AND current_coverage.source_endpoint = universe.source_endpoint
             AND current_coverage.disclosure_scope = universe.disclosure_scope
             AND current_coverage.disclosure_scope_family = universe.disclosure_scope_family
        )
        SELECT ?, ?,
               'SCOPE:' || cast(report_period_end AS VARCHAR) || ':' || stock_code || ':' ||
                   source_endpoint || ':' || disclosure_scope_family || ':' || vehicle_id,
               report_period_end, previous_report_period_end, stock_code, vehicle_id,
               source_endpoint, disclosure_scope, disclosure_scope_family,
               CASE WHEN previous_comparable AND current_comparable AND was_observed AND is_observed
                         THEN 'CONTINUED_TOP10'
                    WHEN previous_comparable AND current_comparable AND is_observed
                         THEN 'ENTERED_TOP10'
                    WHEN previous_comparable AND current_comparable AND was_observed
                         THEN 'EXITED_TOP10'
                    ELSE 'SCOPE_NOT_COMPARABLE' END,
               previous_comparable AND current_comparable,
               CASE WHEN NOT (previous_comparable AND current_comparable) THEN 'UNKNOWN'
                    WHEN is_observed THEN 'OBSERVED' ELSE 'OUT_OF_DISCLOSED_SCOPE' END,
               ?,
               CASE WHEN previous_comparable AND current_comparable THEN NULL
                    ELSE 'previous_or_current_normalization_coverage_not_comparable' END
        FROM event_base
        """,
        [run_id, INSTITUTION_SCHEMA_VERSION, COMPANY_SOURCE_AUTHORITY],
    )
    connection.execute(
        """
        UPDATE fact.observed_institution_position position
        SET scope_comparable = coalesce(scope.scope_comparable, FALSE)
        FROM (
            SELECT report_period_end, stock_code, vehicle_id, disclosure_scope_family,
                   bool_and(scope_comparable) AS scope_comparable
            FROM fact.institution_scope_event WHERE run_id = ?
            GROUP BY report_period_end, stock_code, vehicle_id, disclosure_scope_family
        ) scope
        WHERE position.run_id = ? AND position.source_authority = ?
          AND position.report_period_end = scope.report_period_end
          AND position.stock_code = scope.stock_code AND position.vehicle_id = scope.vehicle_id
          AND position.disclosure_scope_family = scope.disclosure_scope_family
        """,
        [run_id, run_id, COMPANY_SOURCE_AUTHORITY],
    )
    connection.execute(
        """
        UPDATE fact.observed_institution_position
        SET scope_comparable = FALSE
        WHERE run_id = ? AND source_authority = ? AND scope_comparable IS NULL
        """,
        [run_id, COMPANY_SOURCE_AUTHORITY],
    )



def _formal_quarter_ends(start: date, end: date) -> tuple[date, ...]:
    # Delegates to the single period-grid authority (periods.py, P1-5).
    return _grid_quarter_ends(start, end)
