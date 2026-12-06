"""Presentation, release gates and indexes (step 8j)."""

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
from .institution_ddl import COMPANY_SOURCE_AUTHORITY, PUBLIC_SOURCE_AUTHORITY

def _materialize_presentation(connection: duckdb.DuckDBPyConnection, *, run_id: str) -> None:
    connection.execute(
        """
        INSERT INTO presentation.institution_quadrant
        SELECT run_id, institution_schema_version, report_period_end, stock_code, coalesce(stock_name, stock_code), stock_code,
               stock_name, industry_l2_name, concept_tags, disclosure_scope_family, institution_class,
               observed_shares, observed_market_value, vehicle_count, manager_count,
               add_vehicle_count, reduce_vehicle_count, entered_scope_vehicle_count, exited_scope_vehicle_count,
               scope_comparable, net_breadth, observed_net_capital_change, ownership_float_ratio,
               ownership_ratio_denominator, net_breadth, observed_net_capital_change,
               net_breadth_product, x_product, net_observed_capital_flow_qfq,
               top10_disclosed_shares_pct_circulating_shares,
               net_breadth_product_qoq_delta, net_breadth_product_yoy_delta,
               net_observed_capital_flow_qfq_qoq_delta, net_observed_capital_flow_qfq_yoy_delta,
               top10_disclosed_shares_pct_circulating_shares_qoq_delta,
               top10_disclosed_shares_pct_circulating_shares_yoy_delta,
               report_period_return_pct, report_period_yoy_return_pct, announcement_interval_return_pct,
               report_period_price_trade_date, report_period_raw_close, report_period_qfq_close,
               report_period_qfq_anchor_date, report_period_price_source, report_period_price_null_reason,
               price_observation_type, price_is_derived, is_external_institution,
               is_employee_internal_capital, is_count_eligible,
               classification_quality, completeness_scope
        FROM mart.stock_institution_period WHERE run_id = ?
        """,
        [run_id],
    )
    connection.execute(
        "INSERT INTO presentation.stock_institution_timeline SELECT * FROM presentation.institution_quadrant WHERE run_id = ?",
        [run_id],
    )
    connection.execute(
        "INSERT INTO presentation.institution_reverse_lookup SELECT * FROM mart.institution_stock_period WHERE run_id = ?",
        [run_id],
    )
    connection.execute(
        """
        INSERT INTO presentation.institution_quality_summary
        SELECT ?, ?, 'unresolved_classification_queue', count(*), 'Visible unresolved or quarantined company-holder observations.'
        FROM quality.institution_classification_queue WHERE run_id = ?
        UNION ALL
        SELECT ?, ?, 'quarantined_observations', count(*), 'Excluded from canonical positions.'
        FROM fact.holder_disclosure_observation WHERE run_id = ? AND is_quarantined
        UNION ALL
        SELECT ?, ?, 'canonical_positions', count(*), 'Unique economic positions at period-stock-vehicle grain.'
        FROM fact.observed_institution_position WHERE run_id = ?
        UNION ALL
        SELECT ?, ?, 'dedup_conflicts', count(*), 'Cross-source, account, and authority conflicts retained for audit.'
        FROM audit.institution_dedup_conflict WHERE run_id = ?
        """,
        [
            run_id,
            INSTITUTION_SCHEMA_VERSION,
            run_id,
            run_id,
            INSTITUTION_SCHEMA_VERSION,
            run_id,
            run_id,
            INSTITUTION_SCHEMA_VERSION,
            run_id,
            run_id,
            INSTITUTION_SCHEMA_VERSION,
            run_id,
        ],
    )
    connection.execute(
        """
        UPDATE meta.institution_run_manifest
        SET public_position_count = (SELECT count(*) FROM fact.observed_institution_position WHERE run_id = ? AND source_authority = ?),
            company_position_count = (SELECT count(*) FROM fact.observed_institution_position WHERE run_id = ? AND source_authority = ?),
            quarantined_observation_count = (SELECT count(*) FROM fact.holder_disclosure_observation WHERE run_id = ? AND is_quarantined)
        WHERE run_id = ?
        """,
        [run_id, PUBLIC_SOURCE_AUTHORITY, run_id, COMPANY_SOURCE_AUTHORITY, run_id, run_id],
    )



def _validate_release_gates(connection: duckdb.DuckDBPyConnection, *, config: InstitutionConfig, run_id: str) -> None:
    checks = {
        "one_schema_version": "SELECT count(*) = 1 FROM meta.institution_schema_version",
        "one_base_reference": "SELECT count(*) = 1 FROM meta.base_warehouse_reference",
        "formal_period_cap": (
            "SELECT count(*) = 0 FROM fact.observed_institution_position "
            f"WHERE report_period_end < DATE '{config.published_period_ends[0].isoformat()}' "
            f"OR report_period_end > DATE '{config.formal_max_period_end.isoformat()}'"
        ),
        "canonical_position_key": """
            SELECT count(*) = 0 FROM (
                SELECT report_period_end, stock_code, vehicle_id, count(*) AS n
                FROM fact.observed_institution_position GROUP BY 1, 2, 3 HAVING n > 1
            )
        """,
        "public_reconciliation": """
            SELECT count(*) = 0 FROM (
                SELECT coalesce(s.report_period_end, p.report_period_end) AS period_end,
                       coalesce(s.stock_code, p.stock_code) AS stock_code,
                       coalesce(s.product_id, p.vehicle_id) AS product_id
                FROM staging.v21_public_source s
                FULL OUTER JOIN (
                    SELECT * FROM fact.observed_institution_position WHERE source_authority = 'V21_PRODUCT_DISCLOSURE'
                ) p
                  ON p.report_period_end = s.report_period_end AND p.stock_code = s.stock_code
                 AND p.vehicle_id = s.product_id AND p.entity_id = s.product_id
                WHERE p.vehicle_id IS NULL OR s.product_id IS NULL
                   OR p.observed_shares IS DISTINCT FROM s.observed_shares
                   OR p.observed_market_value IS DISTINCT FROM s.observed_market_value
                   OR p.representative_share_code IS DISTINCT FROM s.representative_share_code
            )
        """,
        "base_hash_reference": "SELECT base_sha256 = (SELECT base_sha256 FROM meta.institution_run_manifest LIMIT 1) FROM meta.base_warehouse_reference",
        "no_company_public_position": "SELECT count(*) = 0 FROM fact.observed_institution_position WHERE source_authority = 'COMPANY_HOLDER_OBSERVATION' AND institution_class = 'PUBLIC_FUND'",
        "company_actions_unknown": "SELECT count(*) = 0 FROM fact.observed_institution_position WHERE source_authority = 'COMPANY_HOLDER_OBSERVATION' AND (position_action <> 'UNKNOWN' OR observed_capital_flow IS NOT NULL)",
        "scope_event_comparability": "SELECT count(*) = 0 FROM fact.institution_scope_event WHERE (scope_event = 'SCOPE_NOT_COMPARABLE' AND scope_comparable) OR (scope_event <> 'SCOPE_NOT_COMPARABLE' AND NOT scope_comparable)",
        "scope_family_separation": "SELECT count(*) = 0 FROM fact.institution_scope_event WHERE disclosure_scope_family NOT IN ('COMPANY_TOP10_TOTAL', 'COMPANY_TOP10_FLOAT')",
        "exact_public_ids": "SELECT count(*) = 0 FROM fact.observed_institution_position WHERE source_authority = 'V21_PRODUCT_DISCLOSURE' AND (vehicle_id LIKE 'PUBLIC_FUND:%' OR entity_id <> vehicle_id)",
        "unique_entity_dimension": "SELECT count(*) = 0 FROM (SELECT entity_id, count(*) AS n FROM dim.institution_entity GROUP BY entity_id HAVING n <> 1)",
        "bridge_entity_references": """
            SELECT count(*) = 0
            FROM (SELECT DISTINCT run_id, party_entity_id FROM bridge.vehicle_party_role) r
            LEFT JOIN (
                SELECT run_id, entity_id, count(*) AS entity_rows
                FROM dim.institution_entity GROUP BY run_id, entity_id
            ) e ON e.run_id = r.run_id AND e.entity_id = r.party_entity_id
            WHERE coalesce(e.entity_rows, 0) <> 1
        """,
        "taxonomy_flags": """
            SELECT count(*) = 0
            FROM fact.observed_institution_position p
            JOIN staging.institution_taxonomy t ON t.institution_subtype = p.institution_subtype
            WHERE p.institution_class <> t.institution_class
               OR p.is_external_institution <> t.is_external_institution
               OR p.is_long_term_capital <> t.is_long_term_capital
               OR p.is_active_secondary_market <> t.is_active_secondary_market
               OR p.is_employee_internal_capital <> t.is_employee_internal_capital
               OR p.is_count_eligible <> t.is_count_eligible
        """,
    }
    failures = [name for name, sql in checks.items() if connection.execute(sql).fetchone()[0] is not True]
    if failures:
        raise RuntimeError("Institution V2.2 release gates failed: " + ", ".join(failures))



def _create_indexes(connection: duckdb.DuckDBPyConnection) -> None:
    for statement in (
        "CREATE UNIQUE INDEX uq_institution_position ON fact.observed_institution_position(report_period_end, stock_code, vehicle_id)",
        "CREATE INDEX idx_institution_stock ON fact.observed_institution_position(stock_code, report_period_end)",
        "CREATE INDEX idx_institution_vehicle ON fact.observed_institution_position(vehicle_id, report_period_end)",
        "CREATE INDEX idx_institution_scope_event ON fact.institution_scope_event(stock_code, report_period_end)",
    ):
        connection.execute(statement)
