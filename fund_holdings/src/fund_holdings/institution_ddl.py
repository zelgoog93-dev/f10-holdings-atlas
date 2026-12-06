"""Institution V2.2 schema vocabulary and DDL (step 8j)."""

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

BUILDER_VERSION = "fund_holdings_institution_v2_2_20260720"



PUBLIC_SCOPE_FAMILY = "PUBLIC_FUND"



PUBLIC_SCOPE = "PUBLIC_FUND_PRODUCT_DISCLOSURE"



COMPANY_TOTAL_SCOPE = "COMPANY_TOP10_HOLDERS"



COMPANY_FLOAT_SCOPE = "COMPANY_TOP10_FLOAT_HOLDERS"



COMPANY_TOTAL_SCOPE_FAMILY = "COMPANY_TOP10_TOTAL"



COMPANY_FLOAT_SCOPE_FAMILY = "COMPANY_TOP10_FLOAT"



COMPANY_SCOPE_FAMILIES = frozenset({COMPANY_TOTAL_SCOPE_FAMILY, COMPANY_FLOAT_SCOPE_FAMILY})



PUBLIC_SOURCE_AUTHORITY = "V21_PRODUCT_DISCLOSURE"



COMPANY_SOURCE_AUTHORITY = "COMPANY_HOLDER_OBSERVATION"



VALID_CLASSES = frozenset(item.value for item in InstitutionTopClass)



VALID_SUBTYPES = frozenset(item.value for item in InstitutionSubtype)



def _create_schemas(connection: duckdb.DuckDBPyConnection) -> None:
    for schema in ("meta", "dim", "bridge", "fact", "audit", "quality", "mart", "presentation", "staging"):
        connection.execute(f"CREATE SCHEMA {schema}")



def _create_tables(connection: duckdb.DuckDBPyConnection) -> None:
    statements = (
        """
        CREATE TABLE meta.institution_schema_version (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL,
            base_schema_version VARCHAR NOT NULL, builder_version VARCHAR NOT NULL, built_at_utc VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE meta.institution_run_manifest (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL,
            base_schema_version VARCHAR NOT NULL, status VARCHAR NOT NULL, release_status VARCHAR NOT NULL,
            started_at VARCHAR NOT NULL, completed_at VARCHAR, base_db_path VARCHAR NOT NULL,
            output_db_path VARCHAR NOT NULL, base_sha256 VARCHAR NOT NULL, normalized_parquet_count BIGINT NOT NULL,
            public_position_count BIGINT, company_position_count BIGINT, quarantined_observation_count BIGINT
        )
        """,
        """
        CREATE TABLE meta.base_warehouse_reference (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL,
            base_db_path VARCHAR NOT NULL, base_sha256 VARCHAR NOT NULL, base_schema_version VARCHAR NOT NULL,
            base_run_id VARCHAR, base_manifest_status VARCHAR NOT NULL, validated_at VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE dim.institution_entity (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, entity_id VARCHAR NOT NULL,
            entity_name VARCHAR NOT NULL, normalized_entity_name VARCHAR, entity_kind VARCHAR NOT NULL,
            institution_class VARCHAR NOT NULL, institution_subtype VARCHAR NOT NULL,
            is_external_institution BOOLEAN NOT NULL, is_long_term_capital BOOLEAN NOT NULL,
            is_active_secondary_market BOOLEAN NOT NULL, is_employee_internal_capital BOOLEAN NOT NULL,
            classification_confidence VARCHAR NOT NULL, classifier_rule_version VARCHAR NOT NULL,
            manual_review_status VARCHAR NOT NULL, effective_from DATE, effective_to DATE, evidence_source VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE dim.investment_vehicle (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, vehicle_id VARCHAR NOT NULL,
            entity_id VARCHAR NOT NULL, vehicle_name VARCHAR NOT NULL, normalized_vehicle_name VARCHAR,
            institution_class VARCHAR NOT NULL, institution_subtype VARCHAR NOT NULL,
            is_external_institution BOOLEAN NOT NULL, is_long_term_capital BOOLEAN NOT NULL,
            is_active_secondary_market BOOLEAN NOT NULL, is_employee_internal_capital BOOLEAN NOT NULL,
            is_count_eligible BOOLEAN NOT NULL, classification_confidence VARCHAR NOT NULL,
            classifier_rule_version VARCHAR NOT NULL, manual_review_status VARCHAR NOT NULL,
            effective_from DATE, effective_to DATE, evidence_source VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE dim.holder_alias (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, holder_alias_id VARCHAR NOT NULL,
            raw_holder_name VARCHAR NOT NULL, normalized_holder_name VARCHAR, entity_id VARCHAR, vehicle_id VARCHAR,
            classifier_rule_version VARCHAR NOT NULL, effective_from DATE, effective_to DATE,
            evidence_source VARCHAR NOT NULL, classification_confidence VARCHAR NOT NULL,
            manual_review_status VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE bridge.vehicle_party_role (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, vehicle_id VARCHAR NOT NULL,
            party_entity_id VARCHAR NOT NULL, party_name VARCHAR NOT NULL, party_role VARCHAR NOT NULL,
            effective_from DATE, effective_to DATE, evidence_source VARCHAR NOT NULL,
            classification_confidence VARCHAR NOT NULL, manual_review_status VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE fact.holder_disclosure_observation (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, holder_observation_id VARCHAR NOT NULL,
            report_period_end DATE, stock_code VARCHAR, stock_name VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR,
            raw_holder_name VARCHAR NOT NULL,
            normalized_holder_name VARCHAR, holder_type VARCHAR, source_endpoint VARCHAR NOT NULL,
            disclosure_scope VARCHAR NOT NULL, disclosure_scope_family VARCHAR NOT NULL,
            request_period_end DATE, provider_returned_period_end DATE, announcement_date DATE,
            announcement_version VARCHAR, source_row_id VARCHAR NOT NULL, source_page_path VARCHAR,
            source_page_response_sha256 VARCHAR, source_page_file_sha256 VARCHAR, original_unit VARCHAR,
            observed_shares DOUBLE, observed_market_value DOUBLE, reported_ownership_ratio DOUBLE,
            ratio_denominator_definition VARCHAR, pagination_complete BOOLEAN NOT NULL,
            request_period_matched BOOLEAN NOT NULL, latest_valid BOOLEAN NOT NULL,
            unit_status VARCHAR NOT NULL, denominator_status VARCHAR NOT NULL,
            vehicle_id VARCHAR, entity_id VARCHAR, account_id VARCHAR, accounts_disjoint BOOLEAN,
            institution_class VARCHAR NOT NULL, institution_subtype VARCHAR NOT NULL,
            classification_confidence VARCHAR NOT NULL, classifier_rule_version VARCHAR NOT NULL,
            manual_review_status VARCHAR NOT NULL, is_quarantined BOOLEAN NOT NULL, quarantine_reason VARCHAR
        )
        """,
        """
        CREATE TABLE fact.observed_institution_position (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, report_period_end DATE NOT NULL,
            stock_code VARCHAR NOT NULL, stock_name VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR,
            vehicle_id VARCHAR NOT NULL, entity_id VARCHAR NOT NULL, institution_class VARCHAR NOT NULL,
            institution_subtype VARCHAR NOT NULL, representative_share_code VARCHAR,
            representative_share_name VARCHAR, observed_shares DOUBLE, observed_market_value DOUBLE,
            reported_ownership_ratio DOUBLE, disclosure_scope VARCHAR NOT NULL,
            disclosure_scope_family VARCHAR NOT NULL, scope_comparable BOOLEAN, observation_status VARCHAR NOT NULL,
            source_authority VARCHAR NOT NULL, source_observation_count BIGINT NOT NULL,
            primary_holder_observation_id VARCHAR, position_action VARCHAR NOT NULL,
            observed_capital_flow DOUBLE, action_evidence_source VARCHAR, action_null_reason VARCHAR,
            classification_confidence VARCHAR NOT NULL, classifier_rule_version VARCHAR NOT NULL,
            manual_review_status VARCHAR NOT NULL, is_count_eligible BOOLEAN NOT NULL,
            is_external_institution BOOLEAN NOT NULL, is_long_term_capital BOOLEAN NOT NULL,
            is_active_secondary_market BOOLEAN NOT NULL, is_employee_internal_capital BOOLEAN NOT NULL
        )
        """,
        """
        CREATE TABLE fact.institution_scope_event (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, scope_event_id VARCHAR NOT NULL,
            report_period_end DATE NOT NULL, previous_report_period_end DATE, stock_code VARCHAR NOT NULL,
            vehicle_id VARCHAR NOT NULL, source_endpoint VARCHAR NOT NULL, disclosure_scope VARCHAR NOT NULL,
            disclosure_scope_family VARCHAR NOT NULL,
            scope_event VARCHAR NOT NULL, scope_comparable BOOLEAN NOT NULL,
            observation_status VARCHAR NOT NULL, source_authority VARCHAR NOT NULL, null_reason VARCHAR
        )
        """,
        """
        CREATE TABLE audit.institution_classification_evidence (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, evidence_id VARCHAR NOT NULL,
            entity_id VARCHAR, vehicle_id VARCHAR, raw_holder_name VARCHAR, normalized_holder_name VARCHAR,
            institution_class VARCHAR NOT NULL, institution_subtype VARCHAR NOT NULL,
            classification_confidence VARCHAR NOT NULL, classifier_rule_version VARCHAR NOT NULL,
            manual_review_status VARCHAR NOT NULL, effective_from DATE, effective_to DATE,
            evidence_source VARCHAR NOT NULL, evidence_detail VARCHAR
        )
        """,
        """
        CREATE TABLE audit.institution_dedup_conflict (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, conflict_id VARCHAR NOT NULL,
            report_period_end DATE, stock_code VARCHAR, vehicle_id VARCHAR, holder_observation_id VARCHAR,
            conflict_type VARCHAR NOT NULL, winning_source_authority VARCHAR, detail VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE quality.institution_classification_queue (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, queue_id VARCHAR NOT NULL,
            holder_observation_id VARCHAR, raw_holder_name VARCHAR NOT NULL, normalized_holder_name VARCHAR,
            report_period_end DATE, stock_code VARCHAR, queue_reason VARCHAR NOT NULL,
            proposed_class VARCHAR NOT NULL, classification_confidence VARCHAR NOT NULL,
            manual_review_status VARCHAR NOT NULL, evidence_source VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE mart.stock_institution_period (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, report_period_end DATE NOT NULL,
            stock_code VARCHAR NOT NULL, stock_name VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR,
            disclosure_scope_family VARCHAR NOT NULL, institution_class VARCHAR NOT NULL,
            observed_shares DOUBLE, observed_market_value DOUBLE, vehicle_count BIGINT NOT NULL,
            manager_count BIGINT NOT NULL, external_vehicle_count BIGINT NOT NULL,
            long_term_vehicle_count BIGINT NOT NULL, active_secondary_vehicle_count BIGINT NOT NULL,
            employee_internal_vehicle_count BIGINT NOT NULL, add_vehicle_count BIGINT NOT NULL,
            reduce_vehicle_count BIGINT NOT NULL, entered_scope_vehicle_count BIGINT NOT NULL,
            exited_scope_vehicle_count BIGINT NOT NULL, scope_comparable BOOLEAN NOT NULL,
            net_breadth BIGINT, observed_net_capital_change DOUBLE, ownership_float_ratio DOUBLE,
            ownership_ratio_denominator VARCHAR, net_breadth_product BIGINT, x_product BIGINT,
            net_observed_capital_flow_qfq DOUBLE, top10_disclosed_shares_pct_circulating_shares DOUBLE,
            net_breadth_product_qoq_delta BIGINT, net_breadth_product_yoy_delta BIGINT,
            net_observed_capital_flow_qfq_qoq_delta DOUBLE,
            net_observed_capital_flow_qfq_yoy_delta DOUBLE,
            top10_disclosed_shares_pct_circulating_shares_qoq_delta DOUBLE,
            top10_disclosed_shares_pct_circulating_shares_yoy_delta DOUBLE,
            report_period_return_pct DOUBLE, report_period_yoy_return_pct DOUBLE,
            announcement_interval_return_pct DOUBLE, report_period_price_trade_date DATE,
            report_period_raw_close DOUBLE, report_period_qfq_close DOUBLE,
            report_period_qfq_anchor_date DATE, report_period_price_source VARCHAR,
            report_period_price_null_reason VARCHAR, price_observation_type VARCHAR,
            price_is_derived BOOLEAN, is_external_institution BOOLEAN NOT NULL,
            is_employee_internal_capital BOOLEAN NOT NULL, is_count_eligible BOOLEAN NOT NULL,
            classification_quality VARCHAR NOT NULL, completeness_scope VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE mart.institution_stock_period (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, report_period_end DATE NOT NULL,
            institution_id VARCHAR NOT NULL, institution_name VARCHAR NOT NULL, stock_code VARCHAR NOT NULL,
            stock_name VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR,
            disclosure_scope_family VARCHAR NOT NULL, institution_class VARCHAR NOT NULL,
            institution_subtype VARCHAR NOT NULL, observed_shares DOUBLE, observed_market_value DOUBLE,
            vehicle_count BIGINT NOT NULL, manager_count BIGINT NOT NULL, position_action VARCHAR NOT NULL,
            classification_confidence VARCHAR NOT NULL, completeness_scope VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE mart.institution_industry_period (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, report_period_end DATE NOT NULL,
            institution_id VARCHAR NOT NULL, institution_name VARCHAR NOT NULL, industry_l2_name VARCHAR,
            disclosure_scope_family VARCHAR NOT NULL, institution_class VARCHAR NOT NULL,
            observed_shares DOUBLE, observed_market_value DOUBLE, vehicle_count BIGINT NOT NULL,
            manager_count BIGINT NOT NULL, completeness_scope VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE mart.institution_class_period (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, report_period_end DATE NOT NULL,
            disclosure_scope_family VARCHAR NOT NULL, institution_class VARCHAR NOT NULL,
            observed_shares DOUBLE, observed_market_value DOUBLE, vehicle_count BIGINT NOT NULL,
            manager_count BIGINT NOT NULL, completeness_scope VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE presentation.institution_quadrant (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, report_period_end DATE NOT NULL,
            entity_id VARCHAR NOT NULL, entity_name VARCHAR NOT NULL, stock_code VARCHAR NOT NULL,
            stock_name VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR,
            disclosure_scope_family VARCHAR NOT NULL, institution_class VARCHAR NOT NULL,
            observed_shares DOUBLE, observed_market_value DOUBLE, vehicle_count BIGINT NOT NULL,
            manager_count BIGINT NOT NULL, add_vehicle_count BIGINT NOT NULL,
            reduce_vehicle_count BIGINT NOT NULL, entered_scope_vehicle_count BIGINT NOT NULL,
            exited_scope_vehicle_count BIGINT NOT NULL, scope_comparable BOOLEAN NOT NULL,
            net_breadth BIGINT, observed_net_capital_change DOUBLE, ownership_float_ratio DOUBLE,
            ownership_ratio_denominator VARCHAR, x BIGINT, y DOUBLE,
            net_breadth_product BIGINT, x_product BIGINT, net_observed_capital_flow_qfq DOUBLE,
            top10_disclosed_shares_pct_circulating_shares DOUBLE,
            net_breadth_product_qoq_delta BIGINT, net_breadth_product_yoy_delta BIGINT,
            net_observed_capital_flow_qfq_qoq_delta DOUBLE,
            net_observed_capital_flow_qfq_yoy_delta DOUBLE,
            top10_disclosed_shares_pct_circulating_shares_qoq_delta DOUBLE,
            top10_disclosed_shares_pct_circulating_shares_yoy_delta DOUBLE,
            report_period_return_pct DOUBLE, report_period_yoy_return_pct DOUBLE,
            announcement_interval_return_pct DOUBLE, report_period_price_trade_date DATE,
            report_period_raw_close DOUBLE, report_period_qfq_close DOUBLE,
            report_period_qfq_anchor_date DATE, report_period_price_source VARCHAR,
            report_period_price_null_reason VARCHAR, price_observation_type VARCHAR,
            price_is_derived BOOLEAN, is_external_institution BOOLEAN NOT NULL,
            is_employee_internal_capital BOOLEAN NOT NULL, is_count_eligible BOOLEAN NOT NULL,
            classification_quality VARCHAR NOT NULL, completeness_scope VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE presentation.stock_institution_timeline AS
        SELECT * FROM presentation.institution_quadrant WHERE FALSE
        """,
        """
        CREATE TABLE presentation.institution_reverse_lookup AS
        SELECT * FROM mart.institution_stock_period WHERE FALSE
        """,
        """
        CREATE TABLE presentation.institution_quality_summary (
            run_id VARCHAR NOT NULL, institution_schema_version VARCHAR NOT NULL, metric VARCHAR NOT NULL,
            metric_value BIGINT NOT NULL, detail VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE staging.v21_public_source AS
        SELECT NULL::DATE AS report_period_end, NULL::VARCHAR AS stock_code, NULL::VARCHAR AS stock_name,
               NULL::VARCHAR AS industry_l2_name, NULL::VARCHAR AS concept_tags, NULL::VARCHAR AS product_id,
               NULL::VARCHAR AS product_name, NULL::VARCHAR AS representative_share_code,
               NULL::VARCHAR AS representative_share_name, NULL::VARCHAR AS fund_manager,
               NULL::VARCHAR AS fund_company_namespace, NULL::VARCHAR AS fund_type,
               NULL::VARCHAR AS institution_subtype, NULL::VARCHAR AS subtype_classification_confidence,
               NULL::DOUBLE AS observed_shares, NULL::DOUBLE AS observed_market_value
        WHERE FALSE
        """,
        """
        CREATE TABLE staging.v21_stock_metrics (
            report_period_end DATE, stock_code VARCHAR, net_breadth_product BIGINT, x_product BIGINT,
            net_observed_capital_flow_qfq DOUBLE, top10_disclosed_shares_pct_circulating_shares DOUBLE,
            net_breadth_product_qoq_delta BIGINT, net_breadth_product_yoy_delta BIGINT,
            net_observed_capital_flow_qfq_qoq_delta DOUBLE,
            net_observed_capital_flow_qfq_yoy_delta DOUBLE,
            top10_disclosed_shares_pct_circulating_shares_qoq_delta DOUBLE,
            top10_disclosed_shares_pct_circulating_shares_yoy_delta DOUBLE,
            report_period_return_pct DOUBLE, report_period_yoy_return_pct DOUBLE,
            announcement_interval_return_pct DOUBLE, report_period_price_trade_date DATE,
            report_period_raw_close DOUBLE, report_period_qfq_close DOUBLE,
            report_period_qfq_anchor_date DATE, report_period_price_source VARCHAR,
            report_period_price_null_reason VARCHAR, price_observation_type VARCHAR,
            price_is_derived BOOLEAN
        )
        """,
        """
        CREATE TABLE staging.institution_taxonomy (
            institution_subtype VARCHAR NOT NULL, institution_class VARCHAR NOT NULL,
            is_external_institution BOOLEAN NOT NULL, is_long_term_capital BOOLEAN NOT NULL,
            is_active_secondary_market BOOLEAN NOT NULL, is_employee_internal_capital BOOLEAN NOT NULL,
            is_count_eligible BOOLEAN NOT NULL
        )
        """,
        """
        CREATE TABLE staging.company_normalized (
            run_id VARCHAR NOT NULL, source_file VARCHAR NOT NULL, report_period_end DATE, stock_code VARCHAR,
            stock_name VARCHAR, raw_holder_name VARCHAR, normalized_holder_name VARCHAR, holder_type VARCHAR,
            source_endpoint VARCHAR, disclosure_scope VARCHAR, disclosure_scope_family VARCHAR,
            request_period_end DATE, provider_returned_period_end DATE, announcement_date DATE,
            announcement_version VARCHAR, source_row_id VARCHAR, source_page_path VARCHAR,
            source_page_response_sha256 VARCHAR, source_page_file_sha256 VARCHAR,
            original_unit VARCHAR, observed_shares DOUBLE,
            observed_market_value DOUBLE, reported_ownership_ratio DOUBLE, ratio_denominator_definition VARCHAR,
            pagination_complete BOOLEAN, request_period_matched BOOLEAN, latest_valid BOOLEAN,
            unit_status VARCHAR, denominator_status VARCHAR, vehicle_id VARCHAR, entity_id VARCHAR,
            public_fund_product_id VARCHAR, account_id VARCHAR, accounts_disjoint BOOLEAN,
            manager_id VARCHAR, manager_name VARCHAR,
            institution_class VARCHAR, institution_subtype VARCHAR, classification_confidence VARCHAR,
            classifier_rule_version VARCHAR, manual_review_status VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR,
            forced_quarantine BOOLEAN NOT NULL, source_quarantine_reason VARCHAR
        )
        """,
        """
        CREATE TABLE staging.institution_holder_coverage (
            run_id VARCHAR NOT NULL, source_file VARCHAR NOT NULL, source_endpoint VARCHAR NOT NULL,
            disclosure_scope VARCHAR NOT NULL, disclosure_scope_family VARCHAR NOT NULL,
            stock_code VARCHAR NOT NULL, requested_period DATE, provider_returned_period DATE,
            status VARCHAR NOT NULL, pagination_complete BOOLEAN, request_period_matched BOOLEAN,
            latest_valid BOOLEAN, unit_status VARCHAR, denominator_status VARCHAR, row_count BIGINT,
            ledger_path VARCHAR, ledger_sha256 VARCHAR
        )
        """,
    )
    for statement in statements:
        connection.execute(statement)
