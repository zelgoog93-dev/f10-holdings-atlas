"""Institution mart materialization (step 8j)."""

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
from .institutions import InstitutionSubtype, InstitutionTopClass, TRUTH_TABLE
from .dbutil import relation_accessible as _relation_exists, relation_columns as _db_relation_columns
from .fileutil import write_json_atomic as _fu_write_json_atomic, write_parquet_atomic as _fu_write_parquet_atomic
from .timeutil import new_run_id as _tu_new_run_id, now_utc as _now_utc, safe_run_id as _safe_run_id
from .holder_names import normalize_holder_name as _canonical_normalize_holder_name

def _materialize_marts(
    connection: duckdb.DuckDBPyConnection,
    *,
    config: InstitutionConfig,
    run_id: str,
) -> None:
    published_start = config.published_period_ends[0].isoformat()
    connection.execute(
        """
        CREATE TABLE staging.position_managers AS
        SELECT DISTINCT p.run_id, p.report_period_end, p.stock_code, p.vehicle_id, r.party_entity_id
        FROM fact.observed_institution_position p
        JOIN bridge.vehicle_party_role r ON r.run_id = p.run_id AND r.vehicle_id = p.vehicle_id AND r.party_role = 'MANAGER'
         AND (r.effective_from IS NULL OR r.effective_from <= p.report_period_end)
         AND (r.effective_to IS NULL OR r.effective_to >= p.report_period_end)
        WHERE p.run_id = ? AND p.is_count_eligible
        """,
        [run_id],
    )
    connection.execute(
        f"""
        INSERT INTO mart.stock_institution_period
        WITH observation_identity AS (
            SELECT report_period_end, stock_code, source_endpoint, disclosure_scope, disclosure_scope_family,
                   vehicle_id, any_value(stock_name) AS stock_name, any_value(industry_l2_name) AS industry_l2_name,
                   any_value(concept_tags) AS concept_tags, any_value(institution_class) AS institution_class,
                   bool_or(institution_class NOT IN ('EMPLOYEE_INTERNAL', 'NOMINEE_CHANNEL', 'UNCLASSIFIED')) AS is_external_institution,
                   bool_or(institution_class = 'EMPLOYEE_INTERNAL') AS is_employee_internal_capital,
                   bool_or(institution_class NOT IN ('NOMINEE_CHANNEL', 'UNCLASSIFIED')) AS is_count_eligible,
                   CASE WHEN bool_and(classification_confidence IN ('EXACT_REGISTRY', 'EXACT_ALIAS', 'MANUAL_VERIFIED')) THEN 'HIGH'
                        WHEN bool_or(classification_confidence = 'UNCLASSIFIED') THEN 'LOW' ELSE 'MEDIUM' END AS classification_quality
            FROM fact.holder_disclosure_observation
            WHERE run_id = ? AND NOT is_quarantined AND vehicle_id IS NOT NULL
            GROUP BY report_period_end, stock_code, source_endpoint, disclosure_scope,
                     disclosure_scope_family, vehicle_id
        ), position_base AS (
            SELECT run_id, institution_schema_version, report_period_end, stock_code, any_value(stock_name) AS stock_name,
                   any_value(industry_l2_name) AS industry_l2_name, any_value(concept_tags) AS concept_tags,
                   disclosure_scope_family, institution_class, sum(observed_shares) AS observed_shares,
                   sum(observed_market_value) AS observed_market_value,
                   count(DISTINCT vehicle_id) FILTER (WHERE is_count_eligible) AS vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (WHERE is_external_institution) AS external_vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (WHERE is_long_term_capital) AS long_term_vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (WHERE is_active_secondary_market) AS active_secondary_vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (WHERE is_employee_internal_capital) AS employee_internal_vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (WHERE position_action = 'ADD') AS add_vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (WHERE position_action = 'REDUCE') AS reduce_vehicle_count,
                   bool_or(is_external_institution) AS is_external_institution,
                   bool_or(is_employee_internal_capital) AS is_employee_internal_capital,
                   bool_or(is_count_eligible) AS is_count_eligible,
                   CASE WHEN bool_and(classification_confidence IN ('EXACT_REGISTRY', 'EXACT_ALIAS', 'MANUAL_VERIFIED')) THEN 'HIGH'
                        WHEN bool_or(classification_confidence = 'UNCLASSIFIED') THEN 'LOW' ELSE 'MEDIUM' END AS classification_quality
            FROM fact.observed_institution_position
            WHERE run_id = ? AND report_period_end >= DATE '{published_start}'
            GROUP BY run_id, institution_schema_version, report_period_end, stock_code,
                     disclosure_scope_family, institution_class
        ), manager_base AS (
            SELECT p.run_id, p.report_period_end, p.stock_code, p.disclosure_scope_family, p.institution_class,
                   count(DISTINCT m.party_entity_id) AS manager_count
            FROM fact.observed_institution_position p
            LEFT JOIN staging.position_managers m ON m.run_id = p.run_id AND m.report_period_end = p.report_period_end
             AND m.stock_code = p.stock_code AND m.vehicle_id = p.vehicle_id
            WHERE p.run_id = ? AND p.is_count_eligible
              AND p.report_period_end >= DATE '{published_start}'
            GROUP BY p.run_id, p.report_period_end, p.stock_code, p.disclosure_scope_family, p.institution_class
        ), scope_event_enriched AS (
            SELECT e.*,
                   coalesce(current_identity.institution_class, previous_identity.institution_class, 'UNCLASSIFIED') AS institution_class,
                   coalesce(current_identity.stock_name, previous_identity.stock_name) AS stock_name,
                   coalesce(current_identity.industry_l2_name, previous_identity.industry_l2_name) AS industry_l2_name,
                   coalesce(current_identity.concept_tags, previous_identity.concept_tags) AS concept_tags,
                   coalesce(current_identity.is_external_institution, previous_identity.is_external_institution, FALSE) AS is_external_institution,
                   coalesce(current_identity.is_employee_internal_capital, previous_identity.is_employee_internal_capital, FALSE) AS is_employee_internal_capital,
                   coalesce(current_identity.is_count_eligible, previous_identity.is_count_eligible, FALSE) AS is_count_eligible,
                   coalesce(current_identity.classification_quality, previous_identity.classification_quality, 'LOW') AS classification_quality,
                   current_identity.vehicle_id IS NOT NULL AS current_observed,
                   EXISTS (
                       SELECT 1 FROM fact.observed_institution_position canonical
                       WHERE canonical.run_id = e.run_id
                         AND canonical.report_period_end = e.report_period_end
                         AND canonical.stock_code = e.stock_code
                         AND canonical.vehicle_id = e.vehicle_id
                   ) AS has_canonical_current_position,
                   EXISTS (
                       SELECT 1 FROM fact.observed_institution_position canonical
                       WHERE canonical.run_id = e.run_id
                         AND canonical.report_period_end = e.previous_report_period_end
                         AND canonical.stock_code = e.stock_code
                         AND canonical.vehicle_id = e.vehicle_id
                   ) AS has_canonical_previous_position
            FROM fact.institution_scope_event e
            LEFT JOIN observation_identity current_identity
              ON current_identity.report_period_end = e.report_period_end
             AND current_identity.stock_code = e.stock_code
             AND current_identity.source_endpoint = e.source_endpoint
             AND current_identity.disclosure_scope = e.disclosure_scope
             AND current_identity.disclosure_scope_family = e.disclosure_scope_family
             AND current_identity.vehicle_id = e.vehicle_id
            LEFT JOIN observation_identity previous_identity
              ON previous_identity.report_period_end = e.previous_report_period_end
             AND previous_identity.stock_code = e.stock_code
             AND previous_identity.source_endpoint = e.source_endpoint
             AND previous_identity.disclosure_scope = e.disclosure_scope
             AND previous_identity.disclosure_scope_family = e.disclosure_scope_family
             AND previous_identity.vehicle_id = e.vehicle_id
            WHERE e.run_id = ?
        ), scope_base AS (
            SELECT run_id, institution_schema_version, report_period_end, stock_code,
                   disclosure_scope_family, institution_class, any_value(stock_name) AS stock_name,
                   any_value(industry_l2_name) AS industry_l2_name, any_value(concept_tags) AS concept_tags,
                   count(DISTINCT vehicle_id) FILTER (
                       WHERE scope_event = 'ENTERED_TOP10' AND has_canonical_current_position
                   ) AS entered_scope_vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (
                       WHERE scope_event = 'EXITED_TOP10' AND has_canonical_previous_position
                   ) AS exited_scope_vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (
                       WHERE current_observed AND has_canonical_current_position AND is_count_eligible
                   ) AS scope_vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (
                       WHERE current_observed AND has_canonical_current_position
                         AND is_external_institution AND is_count_eligible
                   ) AS scope_external_vehicle_count,
                   count(DISTINCT vehicle_id) FILTER (
                       WHERE current_observed AND has_canonical_current_position
                         AND is_employee_internal_capital AND is_count_eligible
                   ) AS scope_employee_internal_vehicle_count,
                   bool_and(scope_comparable) AS scope_comparable,
                   bool_or(is_external_institution) AS is_external_institution,
                   bool_or(is_employee_internal_capital) AS is_employee_internal_capital,
                   bool_or(is_count_eligible) AS is_count_eligible,
                   any_value(classification_quality) AS classification_quality
            FROM scope_event_enriched
            GROUP BY run_id, institution_schema_version, report_period_end, stock_code,
                     disclosure_scope_family, institution_class
        ), scope_manager_base AS (
            SELECT event.run_id, event.report_period_end, event.stock_code,
                   event.disclosure_scope_family, event.institution_class,
                   count(DISTINCT role.party_entity_id) AS manager_count
            FROM scope_event_enriched event
            LEFT JOIN bridge.vehicle_party_role role
              ON role.run_id = event.run_id AND role.vehicle_id = event.vehicle_id
             AND role.party_role = 'MANAGER'
             AND (role.effective_from IS NULL OR role.effective_from <= event.report_period_end)
             AND (role.effective_to IS NULL OR role.effective_to >= event.report_period_end)
            WHERE event.current_observed AND event.has_canonical_current_position AND event.is_count_eligible
            GROUP BY event.run_id, event.report_period_end, event.stock_code,
                     event.disclosure_scope_family, event.institution_class
        ), scope_ratio_vehicle AS (
            SELECT report_period_end, stock_code, disclosure_scope_family, institution_class, vehicle_id,
                   max(reported_ownership_ratio) AS ownership_float_ratio
            FROM fact.holder_disclosure_observation
            WHERE run_id = ? AND NOT is_quarantined AND vehicle_id IS NOT NULL
              AND disclosure_scope_family = 'COMPANY_TOP10_FLOAT'
              AND ratio_denominator_definition = 'FLOATING_SHARE_CAPITAL'
            GROUP BY report_period_end, stock_code, disclosure_scope_family, institution_class, vehicle_id
        ), scope_ratio AS (
            SELECT report_period_end, stock_code, disclosure_scope_family, institution_class,
                   sum(ownership_float_ratio) / 100.0 AS ownership_float_ratio
            FROM scope_ratio_vehicle GROUP BY report_period_end, stock_code, disclosure_scope_family, institution_class
        ), key_base AS (
            SELECT run_id, institution_schema_version, report_period_end, stock_code,
                   disclosure_scope_family, institution_class FROM position_base
            UNION
            SELECT run_id, institution_schema_version, report_period_end, stock_code,
                   disclosure_scope_family, institution_class FROM scope_base
        )
        SELECT key.run_id, key.institution_schema_version, key.report_period_end, key.stock_code,
               coalesce(position.stock_name, scope.stock_name),
               coalesce(position.industry_l2_name, scope.industry_l2_name),
               coalesce(position.concept_tags, scope.concept_tags), key.disclosure_scope_family,
               key.institution_class, position.observed_shares, position.observed_market_value,
               CASE WHEN key.disclosure_scope_family IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')
                    THEN coalesce(scope.scope_vehicle_count, position.vehicle_count, 0)
                    ELSE coalesce(position.vehicle_count, 0) END,
               CASE WHEN key.disclosure_scope_family IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')
                    THEN coalesce(scope_manager.manager_count, manager.manager_count, 0)
                    ELSE coalesce(manager.manager_count, 0) END,
               CASE WHEN key.disclosure_scope_family IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')
                    THEN coalesce(scope.scope_external_vehicle_count, position.external_vehicle_count, 0)
                    ELSE coalesce(position.external_vehicle_count, 0) END,
               coalesce(position.long_term_vehicle_count, 0),
               coalesce(position.active_secondary_vehicle_count, 0),
               CASE WHEN key.disclosure_scope_family IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')
                    THEN coalesce(scope.scope_employee_internal_vehicle_count, position.employee_internal_vehicle_count, 0)
                    ELSE coalesce(position.employee_internal_vehicle_count, 0) END,
               coalesce(position.add_vehicle_count, 0), coalesce(position.reduce_vehicle_count, 0),
               coalesce(scope.entered_scope_vehicle_count, 0), coalesce(scope.exited_scope_vehicle_count, 0),
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN TRUE
                    ELSE coalesce(scope.scope_comparable, FALSE) END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND'
                    THEN coalesce(metric.net_breadth_product, metric.x_product,
                                  position.add_vehicle_count - position.reduce_vehicle_count) END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND'
                    THEN metric.net_observed_capital_flow_qfq END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND'
                    THEN metric.top10_disclosed_shares_pct_circulating_shares
                    WHEN key.disclosure_scope_family = 'COMPANY_TOP10_FLOAT'
                    THEN ratio.ownership_float_ratio END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN 'CIRCULATING_SHARES'
                    WHEN key.disclosure_scope_family = 'COMPANY_TOP10_FLOAT' THEN 'FLOATING_SHARE_CAPITAL' END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND'
                    THEN coalesce(metric.net_breadth_product, metric.x_product,
                                  position.add_vehicle_count - position.reduce_vehicle_count) END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND'
                    THEN coalesce(metric.x_product, metric.net_breadth_product,
                                  position.add_vehicle_count - position.reduce_vehicle_count) END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.net_observed_capital_flow_qfq END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.top10_disclosed_shares_pct_circulating_shares END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.net_breadth_product_qoq_delta END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.net_breadth_product_yoy_delta END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.net_observed_capital_flow_qfq_qoq_delta END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.net_observed_capital_flow_qfq_yoy_delta END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.top10_disclosed_shares_pct_circulating_shares_qoq_delta END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.top10_disclosed_shares_pct_circulating_shares_yoy_delta END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.report_period_return_pct END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.report_period_yoy_return_pct END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.announcement_interval_return_pct END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.report_period_price_trade_date END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.report_period_raw_close END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.report_period_qfq_close END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.report_period_qfq_anchor_date END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.report_period_price_source END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.report_period_price_null_reason END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.price_observation_type END,
               CASE WHEN key.disclosure_scope_family = 'PUBLIC_FUND' THEN metric.price_is_derived END,
               coalesce(position.is_external_institution, scope.is_external_institution, FALSE),
               coalesce(position.is_employee_internal_capital, scope.is_employee_internal_capital, FALSE),
               coalesce(position.is_count_eligible, scope.is_count_eligible, FALSE),
               coalesce(position.classification_quality, scope.classification_quality, 'LOW'),
               CASE WHEN key.disclosure_scope_family IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')
                    THEN 'LOWER_BOUND_' || key.disclosure_scope_family ELSE 'PUBLIC_FUND_DISCLOSURE' END
        FROM key_base key
        LEFT JOIN position_base position USING (
            run_id, institution_schema_version, report_period_end, stock_code,
            disclosure_scope_family, institution_class
        )
        LEFT JOIN manager_base manager USING (
            run_id, report_period_end, stock_code, disclosure_scope_family, institution_class
        )
        LEFT JOIN scope_manager_base scope_manager USING (
            run_id, report_period_end, stock_code, disclosure_scope_family, institution_class
        )
        LEFT JOIN scope_base scope USING (
            run_id, institution_schema_version, report_period_end, stock_code,
            disclosure_scope_family, institution_class
        )
        LEFT JOIN scope_ratio ratio USING (
            report_period_end, stock_code, disclosure_scope_family, institution_class
        )
        LEFT JOIN staging.v21_stock_metrics metric
          ON metric.report_period_end = key.report_period_end AND metric.stock_code = key.stock_code
        """,
        [run_id, run_id, run_id, run_id, run_id],
    )
    connection.execute(
        f"""
        INSERT INTO mart.institution_stock_period
        SELECT p.run_id, p.institution_schema_version, p.report_period_end, p.vehicle_id, v.vehicle_name, p.stock_code,
               p.stock_name, p.industry_l2_name, p.concept_tags, p.disclosure_scope_family, p.institution_class,
               p.institution_subtype, p.observed_shares, p.observed_market_value,
               CASE WHEN p.is_count_eligible THEN 1 ELSE 0 END,
               coalesce(m.manager_count, 0), p.position_action, p.classification_confidence,
               CASE WHEN p.disclosure_scope_family IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')
                    THEN 'LOWER_BOUND_' || p.disclosure_scope_family ELSE 'PUBLIC_FUND_DISCLOSURE' END
        FROM fact.observed_institution_position p
        JOIN dim.investment_vehicle v ON v.run_id = p.run_id AND v.vehicle_id = p.vehicle_id
        LEFT JOIN (
            SELECT run_id, report_period_end, stock_code, vehicle_id, count(DISTINCT party_entity_id) AS manager_count
            FROM staging.position_managers GROUP BY run_id, report_period_end, stock_code, vehicle_id
        ) m ON m.run_id = p.run_id AND m.report_period_end = p.report_period_end
            AND m.stock_code = p.stock_code AND m.vehicle_id = p.vehicle_id
        WHERE p.run_id = ? AND p.report_period_end >= DATE '{published_start}'
        """,
        [run_id],
    )
    connection.execute(
        """
        INSERT INTO mart.institution_industry_period
        WITH amount_base AS (
            SELECT i.run_id, i.institution_schema_version, i.report_period_end, i.institution_id, i.institution_name,
                   i.industry_l2_name, i.disclosure_scope_family, i.institution_class, sum(i.observed_shares) AS observed_shares,
                   sum(i.observed_market_value) AS observed_market_value, count(DISTINCT i.institution_id) FILTER (WHERE i.vehicle_count = 1) AS vehicle_count,
                   i.completeness_scope
            FROM mart.institution_stock_period i WHERE i.run_id = ?
            GROUP BY i.run_id, i.institution_schema_version, i.report_period_end, i.institution_id, i.institution_name,
                     i.industry_l2_name, i.disclosure_scope_family, i.institution_class, i.completeness_scope
        ), manager_base AS (
            SELECT a.run_id, a.report_period_end, a.institution_id, a.industry_l2_name, a.disclosure_scope_family,
                   count(DISTINCT r.party_entity_id) AS manager_count
            FROM amount_base a
            LEFT JOIN bridge.vehicle_party_role r ON r.run_id = a.run_id AND r.vehicle_id = a.institution_id AND r.party_role = 'MANAGER'
             AND (r.effective_from IS NULL OR r.effective_from <= a.report_period_end)
             AND (r.effective_to IS NULL OR r.effective_to >= a.report_period_end)
            GROUP BY a.run_id, a.report_period_end, a.institution_id, a.industry_l2_name, a.disclosure_scope_family
        )
        SELECT a.run_id, a.institution_schema_version, a.report_period_end, a.institution_id, a.institution_name,
               a.industry_l2_name, a.disclosure_scope_family, a.institution_class, a.observed_shares,
               a.observed_market_value, a.vehicle_count, coalesce(m.manager_count, 0), a.completeness_scope
        FROM amount_base a
        LEFT JOIN manager_base m USING (run_id, report_period_end, institution_id, industry_l2_name, disclosure_scope_family)
        """,
        [run_id],
    )
    connection.execute(
        """
        INSERT INTO mart.institution_class_period
        WITH amount_base AS (
            SELECT i.run_id, i.institution_schema_version, i.report_period_end, i.disclosure_scope_family,
                   i.institution_class, sum(i.observed_shares) AS observed_shares, sum(i.observed_market_value) AS observed_market_value,
                   count(DISTINCT i.institution_id) FILTER (WHERE i.vehicle_count = 1) AS vehicle_count, i.completeness_scope
            FROM mart.institution_stock_period i WHERE i.run_id = ?
            GROUP BY i.run_id, i.institution_schema_version, i.report_period_end, i.disclosure_scope_family,
                     i.institution_class, i.completeness_scope
        ), manager_base AS (
            SELECT i.run_id, i.report_period_end, i.disclosure_scope_family, i.institution_class, i.completeness_scope,
                   count(DISTINCT r.party_entity_id) AS manager_count
            FROM mart.institution_stock_period i
            LEFT JOIN bridge.vehicle_party_role r ON r.run_id = i.run_id AND r.vehicle_id = i.institution_id AND r.party_role = 'MANAGER'
             AND (r.effective_from IS NULL OR r.effective_from <= i.report_period_end)
             AND (r.effective_to IS NULL OR r.effective_to >= i.report_period_end)
            WHERE i.run_id = ?
            GROUP BY i.run_id, i.report_period_end, i.disclosure_scope_family, i.institution_class, i.completeness_scope
        )
        SELECT a.run_id, a.institution_schema_version, a.report_period_end, a.disclosure_scope_family,
               a.institution_class, a.observed_shares, a.observed_market_value, a.vehicle_count,
               coalesce(m.manager_count, 0), a.completeness_scope
        FROM amount_base a
        LEFT JOIN manager_base m USING (run_id, report_period_end, disclosure_scope_family, institution_class, completeness_scope)
        """,
        [run_id, run_id],
    )



def _prune_comparison_baseline_from_formal_facts(
    connection: duckdb.DuckDBPyConnection,
    *,
    config: InstitutionConfig,
    run_id: str,
) -> None:
    """Keep the lag baseline in evidence/staging, not in released facts."""

    connection.execute(
        "DELETE FROM fact.observed_institution_position "
        "WHERE run_id = ? AND report_period_end < ?",
        [run_id, config.published_period_ends[0]],
    )
