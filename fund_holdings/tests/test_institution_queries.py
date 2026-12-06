from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

import fund_holdings.institution_queries as institution_queries
from fund_holdings.institution_builder import build_institution_sidecar
from fund_holdings.institution_config import load_institution_config, sha256_file
from fund_holdings.institution_queries import (
    InstitutionPublishedDataError,
    InstitutionQueryValidationError,
    export_institution_view,
    get_institution,
    get_institution_quadrant,
    get_institution_quality,
    get_institution_types,
    get_institutions,
    get_stock_institutions,
    verify_institution_base_hash,
)


def _published_sidecar(tmp_path: Path):
    base_path = tmp_path / "base.duckdb"
    normalized_dir = tmp_path / "normalized"
    normalized_dir.mkdir()
    with duckdb.connect(str(base_path)) as connection:
        connection.execute("CREATE SCHEMA meta")
        connection.execute("CREATE TABLE meta.schema_version AS SELECT 'base-run' AS run_id, '2.1.0' AS schema_version")
        connection.execute(
            "CREATE TABLE meta.run_manifest AS SELECT 'base-run' AS run_id, '2.1.0' AS schema_version, 'PASSED' AS status, "
            "'2026-07-20T00:00:00Z' AS completed_at"
        )
        connection.execute("CREATE SCHEMA core")
        connection.execute(
            """
            CREATE TABLE core.fact_product_stock_disclosure (
                run_id VARCHAR, schema_version VARCHAR, product_id VARCHAR, product_name VARCHAR,
                representative_share_code VARCHAR, representative_share_name VARCHAR, stock_code VARCHAR,
                stock_name VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR, report_period_end DATE,
                shares DOUBLE, market_value DOUBLE, fund_manager VARCHAR
            )
            """
        )
        connection.execute(
            """
            INSERT INTO core.fact_product_stock_disclosure VALUES
                ('base-run', '2.1.0', 'public-1', 'Public Fund', '000001.OF', 'Public Fund A',
                 '600001.SH', 'Stock One', 'Software', 'AI;Cloud', DATE '2026-03-31', 100, 1000, 'Public Manager'),
                ('base-run', '2.1.0', 'public-1', 'Public Fund', '000001.OF', 'Public Fund A',
                 '600002.SH', 'Stock Two', 'Software', 'AI', DATE '2026-03-31', 30, 300, 'Public Manager')
            """
        )
        connection.execute("CREATE SCHEMA mart")
        connection.execute(
            "CREATE TABLE mart.fact_full_transition AS "
            "SELECT 'base-run'::VARCHAR AS run_id, '2.1.0'::VARCHAR AS schema_version, "
            "DATE '2026-03-31' AS report_period_end, '600001.SH'::VARCHAR AS stock_code, "
            "'public-1'::VARCHAR AS product_id, 'add'::VARCHAR AS action"
        )
        connection.execute("CREATE SCHEMA presentation")
        connection.execute(
            """
            CREATE TABLE presentation.stock_quadrant AS
            SELECT * FROM (VALUES
                ('base-run', '2.1.0', DATE '2026-03-31', '600001.SH', 3::BIGINT, 3::BIGINT, 500.0, 0.02, 1::BIGINT, 2::BIGINT, 50.0, 70.0, 0.08, 0.20, 0.05, DATE '2026-03-31', 10.0, 9.8, DATE '2026-03-31', 'TEST_BASE', NULL::VARCHAR, 'DIRECT_CLOSE', FALSE),
                ('base-run', '2.1.0', DATE '2026-03-31', '600002.SH', 1::BIGINT, 1::BIGINT, 100.0, 0.01, 0::BIGINT, 1::BIGINT, 10.0, 20.0, 0.03, 0.10, 0.02, DATE '2026-03-31', 20.0, 19.5, DATE '2026-03-31', 'TEST_BASE', NULL::VARCHAR, 'DIRECT_CLOSE', FALSE)
            ) metrics(run_id, schema_version, report_period_end, stock_code, net_breadth_product,
                      x_product, net_observed_capital_flow_qfq,
                      top10_disclosed_shares_pct_circulating_shares,
                      net_breadth_product_qoq_delta, net_breadth_product_yoy_delta,
                      net_observed_capital_flow_qfq_qoq_delta,
                      net_observed_capital_flow_qfq_yoy_delta,
                      report_period_return_pct, report_period_yoy_return_pct,
                      announcement_interval_return_pct, report_period_price_trade_date,
                      report_period_raw_close, report_period_qfq_close,
                      report_period_qfq_anchor_date, report_period_price_source,
                      report_period_price_null_reason, price_observation_type, price_is_derived)
            """
        )
    with duckdb.connect() as connection:
        connection.execute(
            """
            COPY (
                SELECT DATE '2026-03-31' AS report_period_end, '600001.SH' AS stock_code,
                       'Stock One' AS stock_name, 'Pension Portfolio' AS holder_name,
                       'Pension Portfolio' AS holder_name_normalized, 'top10_holders' AS source_endpoint,
                       'social-v1' AS vehicle_id, 'SOCIAL_PENSION' AS institution_class,
                       'NATIONAL_SOCIAL_SECURITY_PORTFOLIO' AS institution_subtype,
                       'pension-manager' AS manager_id, 'Pension Manager' AS manager_name,
                       200.0 AS hold_amount, 2000.0 AS market_value, TRUE AS pagination_complete,
                       TRUE AS request_period_matched, TRUE AS latest_valid, 'CLEAR' AS unit_status,
                       'CLEAR' AS denominator_status, 'pension-account' AS account_id, TRUE AS accounts_disjoint
            ) TO ? (FORMAT PARQUET)
            """,
            [str(normalized_dir / "holders.parquet")],
        )
        connection.execute(
            """
            COPY (
                SELECT * FROM (VALUES
                    ('top10_holders', 'COMPANY_TOP10_HOLDERS', 'COMPANY_TOP10_TOTAL', '600001.SH', '2025-12-31', NULL::VARCHAR, 'EMPTY_PROVIDER_RESPONSE', TRUE, FALSE, FALSE, 'UNKNOWN', 'UNKNOWN', 0::BIGINT, 'previous.json', repeat('a', 64)),
                    ('top10_holders', 'COMPANY_TOP10_HOLDERS', 'COMPANY_TOP10_TOTAL', '600001.SH', '2026-03-31', '2026-03-31', 'COMPLETE', TRUE, TRUE, TRUE, 'CLEAR', 'CLEAR', 1::BIGINT, 'current.json', repeat('b', 64))
                ) coverage(source_endpoint, disclosure_scope, disclosure_scope_family, stock_code,
                           requested_period, provider_returned_period, status, pagination_complete,
                           request_period_matched, latest_valid, unit_status, denominator_status,
                           row_count, ledger_path, ledger_sha256)
            ) TO ? (FORMAT PARQUET)
            """,
            [str(normalized_dir / "institution_holder_coverage.parquet")],
        )
    config_path = tmp_path / "institution.toml"
    periods = ", ".join(
        f'"{year}-{month_day}"'
        for year in range(2023, 2027)
        for month_day in ("03-31", "06-30", "09-30", "12-31")
        if f"{year}-{month_day}" <= "2026-03-31"
    )
    config_path.write_text(
        f"""
[release]
published_period_ends = [{periods}]

[institution]
enabled = true
schema_version = "2.2.0"
formal_max_period_end = "2026-03-31"
comparison_baseline = "2022-12-31"
count_unit_default = "manager"
base_sha256 = "{sha256_file(base_path)}"

[institution.paths]
base_db = "base.duckdb"
output_db = "sidecar.duckdb"
candidate_dir = "candidates"
raw_dir = "raw"
normalized_dir = "normalized"
reference_dir = "reference"
report_dir = "reports"
export_dir = "exports"
runtime_dir = "runtime"
""".strip(),
        encoding="utf-8",
    )
    config = load_institution_config(config_path)
    build_institution_sidecar(config, "query-fixture")
    return config


_QUEUE_ROWS_SQL = """
INSERT INTO quality.institution_classification_queue VALUES
    ('query-fixture', '2.2.0', 'QUEUE:TEST-UNCLASSIFIED', 'HO:TEST-1',
     'Mystery Family Trust', 'Mystery Family Trust', DATE '2026-03-31', '600009.SH',
     'UNCLASSIFIED', 'UNCLASSIFIED', 'UNCLASSIFIED', 'PENDING', 'top10_holders'),
    ('query-fixture', '2.2.0', 'QUEUE:TEST-QUARANTINED', 'HO:TEST-2',
     'Ambiguous Duplicate Account', 'Ambiguous Duplicate Account', DATE '2026-03-31', '600010.SH',
     'AMBIGUOUS_DUPLICATE_ACCOUNT', 'UNCLASSIFIED', 'UNCLASSIFIED', 'PENDING', 'top10_holders')
"""


def _queued_sidecar(tmp_path: Path):
    """Published fixture plus two manual-review queue rows.

    Queue rows are work items only: they must never enter canonical positions,
    amounts, counts, flow, or quadrant metrics.
    """

    config = _published_sidecar(tmp_path)
    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute(_QUEUE_ROWS_SQL)
    return config


QUEUE_ONLY_QUALITY_CODES = ("REVIEW_REQUIRED", "QUARANTINED", "UNCLASSIFIED")


def test_institution_queries_are_parameterized_paginated_and_scope_explicit(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)

    types = get_institution_types(config, period="2026Q1")
    assert types["base_schema_version"] == "2.1.0"
    assert {item["institution_class"] for item in types["items"]} == {"PUBLIC_FUND", "SOCIAL_PENSION"}
    assert len(types["periods"]) == 13
    assert types["periods"][0] == "2023-03-31"
    assert types["periods"][-1] == "2026-03-31"
    assert {item["code"] for item in types["classes"]} >= {"PUBLIC_FUND", "SOCIAL_PENSION"}
    assert {item["code"] for item in types["scope_families"]} == {
        "PUBLIC_FUND",
        "COMPANY_TOP10_TOTAL",
        "COMPANY_TOP10_FLOAT",
    }
    assert types["industries"] == ["Software"]
    assert types["concepts"] == ["AI", "Cloud"]
    assert {item["class_code"] for item in types["class_rollups"]} == {"PUBLIC_FUND", "SOCIAL_PENSION"}
    assert types["external_totals"]["observed_market_value"] == 3300.0

    stocks = get_stock_institutions(config, "600001", period="2026Q1", page_size=1)
    assert stocks.total == 2
    assert stocks.page == 1
    assert stocks.items[0]["stock_code"] == "600001.SH"
    assert stocks.items[0]["disclosure_scope_family"] in {"PUBLIC_FUND", "COMPANY_TOP10_TOTAL"}
    assert stocks.base_schema_version == "2.1.0"
    assert stocks.stock_header["stock_code"] == "600001.SH"
    assert {item["class_code"] for item in stocks.composition} == {"PUBLIC_FUND", "SOCIAL_PENSION"}
    assert stocks.timeline
    assert stocks.current_positions == stocks.items

    institutions = get_institutions(config, period="2026Q1", count_unit="manager", min_count=1)
    public = next(item for item in institutions.items if item["institution_id"] == "public-1" and item["entity_kind"] == "VEHICLE")
    assert public["observed_market_value"] == 1300.0
    assert public["manager_count"] == 1
    assert institutions.applied_filters["count_unit"] == "manager"
    managers = get_institutions(config, period="2026Q1", query="Public Manager")
    manager = next(item for item in managers.items if item["entity_kind"] == "MANAGER")
    assert manager["observed_market_value"] is None
    assert manager["vehicle_count"] == 1

    detail = get_institution(config, "public-1", period="2026Q1", page_size=1)
    assert detail["positions"]["total"] == 2
    assert detail["institution"]["institution_subtype"] == "OTHER_PUBLIC_FUND"
    assert detail["institution"]["is_active_secondary_market"] is False
    assert {role["party_role"] for role in detail["roles"]} == {"BENEFICIAL_OWNER", "MANAGER"}
    assert detail["current_holdings"] == detail["holdings"]
    assert detail["timeline"]
    manager_detail = get_institution(config, "MANAGER:public manager", period="2026Q1")
    assert manager_detail["entity_kind"] == "MANAGER"
    assert manager_detail["summary"]["observed_market_value"] is None
    assert len(manager_detail["holdings"]) == 2

    quadrant = get_institution_quadrant(
        config,
        period="2026Q1",
        institution_class="SOCIAL_PENSION",
        count_unit="vehicle",
        min_count=1,
    )
    assert quadrant.total == 1
    assert quadrant.items[0]["completeness_scope"] == "LOWER_BOUND_COMPANY_TOP10_TOTAL"
    assert quadrant.items[0]["net_breadth"] is None
    assert quadrant.items[0]["observed_net_capital_change"] is None
    public_quadrant = get_institution_quadrant(
        config,
        period="2026Q1",
        institution_class="PUBLIC_FUND",
        disclosure_scope_family="PUBLIC_FUND",
    )
    assert public_quadrant.items[0]["net_breadth"] == 3
    assert public_quadrant.items[0]["observed_net_capital_change"] == 500.0
    assert public_quadrant.items[0]["ownership_float_ratio"] == 0.02

    exported = export_institution_view(config, view="quadrant", period="2026Q1", count_unit="manager")
    assert exported.total >= 1
    quality = get_institution_quality(config)
    assert {item["metric"] for item in quality["summary"]} >= {"canonical_positions", "quarantined_observations"}
    assert quality["total_classified"] == 3
    assert quality["publishable_count"] == 3
    assert quality["conflict_count"] >= 0
    assert quality["confidence_summary"]
    assert quality["base_schema_version"] == "2.1.0"


def test_institution_query_rejects_invalid_and_ambiguous_filters(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)

    with pytest.raises(InstitutionQueryValidationError):
        get_stock_institutions(config, "600001.SH; DROP TABLE fact.observed_institution_position")
    with pytest.raises(InstitutionQueryValidationError):
        get_institution_quadrant(config, period="2026Q2")
    with pytest.raises(InstitutionQueryValidationError):
        export_institution_view(config, view="all")
    with pytest.raises(InstitutionQueryValidationError):
        get_institutions(config, query="x" * 129)
    injected = get_institutions(config, query="' OR 1=1 --")
    assert injected.total == 0


def test_normal_queries_do_not_rehash_base_but_explicit_verifier_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _published_sidecar(tmp_path)
    calls = 0

    def fake_verify(_config):
        nonlocal calls
        calls += 1
        return "verified"

    monkeypatch.setattr(institution_queries, "verify_base_sha256", fake_verify)

    assert get_institution_types(config, period="2026Q1")["run_id"] == "query-fixture"
    assert calls == 0
    assert verify_institution_base_hash(config) == "verified"
    assert calls == 1

    def failed_verify(_config):
        raise ValueError("changed")

    monkeypatch.setattr(institution_queries, "verify_base_sha256", failed_verify)
    with pytest.raises(InstitutionPublishedDataError, match="hash"):
        verify_institution_base_hash(config)

    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute("UPDATE meta.base_warehouse_reference SET base_sha256 = repeat('0', 64)")
    with pytest.raises(InstitutionPublishedDataError, match="inconsistent"):
        get_institution_types(config, period="2026Q1")


def test_authoritative_endpoints_reject_queue_status_quality_codes(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)

    for code in QUEUE_ONLY_QUALITY_CODES:
        calls = (
            lambda: get_institutions(config, period="2026Q1", quality=code),
            lambda: get_institution_quadrant(config, period="2026Q1", quality=code),
            lambda: get_stock_institutions(config, "600001", period="2026Q1", quality=code),
            lambda: export_institution_view(config, view="institution", period="2026Q1", quality=code),
            lambda: export_institution_view(config, view="quadrant", period="2026Q1", quality=code),
        )
        for call in calls:
            with pytest.raises(InstitutionQueryValidationError) as excinfo:
                call()
            assert excinfo.value.code == "invalid_institution_parameter"
            assert excinfo.value.status_code == 422
            assert "institution-quality" in str(excinfo.value)
            assert "queue_status" in str(excinfo.value)


def test_authoritative_endpoints_reject_unknown_quality_codes(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)

    with pytest.raises(InstitutionQueryValidationError) as excinfo:
        get_institutions(config, period="2026Q1", quality="NOT_A_REAL_CODE")
    assert excinfo.value.code == "invalid_institution_parameter"
    with pytest.raises(InstitutionQueryValidationError):
        get_institution_quadrant(config, period="2026Q1", quality="NOT_A_REAL_CODE")
    with pytest.raises(InstitutionQueryValidationError):
        get_stock_institutions(config, "600001", period="2026Q1", quality="NOT_A_REAL_CODE")


def test_publishable_quality_returns_only_countable_classified_rows(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)

    institutions = get_institutions(config, period="2026Q1", quality="PUBLISHABLE", page_size=500)
    assert institutions.total == 2
    assert institutions.applied_filters["quality"] == "PUBLISHABLE"
    entity_ids = {item["institution_id"] for item in institutions.items}
    assert "public-1" in entity_ids
    # The pension vehicle is count eligible but classified with UNCLASSIFIED
    # confidence, so it must not survive the PUBLISHABLE filter.
    assert "social-v1" not in entity_ids
    for item in institutions.items:
        if item["entity_kind"] == "VEHICLE":
            assert item["vehicle_count"] >= 1
            assert item["classification_confidence"] != "UNCLASSIFIED"

    default = get_institutions(config, period="2026Q1", page_size=500)
    assert default.total == 4
    assert {item["institution_id"] for item in default.items} >= {"public-1", "social-v1"}

    quadrant = get_institution_quadrant(config, period="2026Q1", quality="PUBLISHABLE", page_size=500)
    assert quadrant.total == 2
    for item in quadrant.items:
        assert item["classification_quality"] in {"HIGH", "MEDIUM"}
        assert item["is_count_eligible"] is True

    stock = get_stock_institutions(config, "600001", period="2026Q1", quality="PUBLISHABLE")
    assert stock.total == 1
    for item in stock.items:
        assert item["classification_confidence"] != "UNCLASSIFIED"
        assert item["is_count_eligible"] is True

    # Reconciliation: the positions behind the PUBLISHABLE-filtered institution
    # view must be exactly the count-eligible, classified canonical positions.
    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        expected_positions = int(
            connection.execute(
                "SELECT count(*) FROM fact.observed_institution_position "
                "WHERE run_id = 'query-fixture' AND is_count_eligible "
                "AND classification_confidence <> 'UNCLASSIFIED'"
            ).fetchone()[0]
        )
    publishable_vehicle_positions = sum(
        item["position_count"] for item in institutions.items if item["entity_kind"] == "VEHICLE"
    )
    assert publishable_vehicle_positions == expected_positions == 2
    quality = get_institution_quality(config)
    assert quality["publishable_count"] == 3
    assert quality["publishable_count"] >= publishable_vehicle_positions


def test_explicit_confidence_code_quality_filter_is_single_dispatched(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)

    institutions = get_institutions(config, period="2026Q1", quality="RULE_MEDIUM", page_size=500)
    assert institutions.total >= 1
    assert {item["institution_id"] for item in institutions.items if item["entity_kind"] == "VEHICLE"} == {"public-1"}
    stock = get_stock_institutions(config, "600001", period="2026Q1", quality="RULE_MEDIUM")
    assert stock.total == 1
    assert all(item["classification_confidence"] == "RULE_MEDIUM" for item in stock.items)


def test_queue_status_reconciles_with_review_counts_and_marks_queue_excluded(tmp_path: Path) -> None:
    config = _queued_sidecar(tmp_path)

    quality = get_institution_quality(config)
    assert quality["review_required_count"] == 2
    assert quality["queue_status"] is None
    assert quality["classification_queue"]["total"] == 2
    assert len(quality["queue"]) == 2

    review = get_institution_quality(config, queue_status="REVIEW_REQUIRED")
    assert review["queue_status"] == "REVIEW_REQUIRED"
    assert review["classification_queue"]["total"] == quality["review_required_count"]
    assert len(review["queue"]) == 2

    quarantined = get_institution_quality(config, queue_status="QUARANTINED")
    assert quarantined["classification_queue"]["total"] == 1
    assert all(row["queue_reason"] != "UNCLASSIFIED" for row in quarantined["queue"])

    unclassified = get_institution_quality(config, queue_status="UNCLASSIFIED")
    assert unclassified["classification_queue"]["total"] == 1
    assert all(row["queue_reason"] == "UNCLASSIFIED" for row in unclassified["queue"])

    assert (
        quarantined["classification_queue"]["total"] + unclassified["classification_queue"]["total"]
        == review["classification_queue"]["total"]
    )

    # The queue payload must be explicitly marked as excluded from holdings statistics.
    assert review["classification_queue"]["applied_filters"]["counted_in_holdings_statistics"] is False
    assert "not counted" in review["queue_semantics"]
    assert "items" not in review

    with pytest.raises(InstitutionQueryValidationError) as excinfo:
        get_institution_quality(config, queue_status="PUBLISHABLE")
    assert excinfo.value.code == "invalid_institution_parameter"
    assert excinfo.value.status_code == 422


def test_queue_rows_never_enter_quadrant_or_holdings_metrics(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    before_quadrant = get_institution_quadrant(config, period="2026Q1", page_size=500)
    before_institutions = get_institutions(config, period="2026Q1", page_size=500)
    before_stock = get_stock_institutions(config, "600001", period="2026Q1")
    before_counts = get_institution_quality(config)

    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute(_QUEUE_ROWS_SQL)

    after_quadrant = get_institution_quadrant(config, period="2026Q1", page_size=500)
    after_institutions = get_institutions(config, period="2026Q1", page_size=500)
    after_stock = get_stock_institutions(config, "600001", period="2026Q1")
    after_counts = get_institution_quality(config)

    # Amount/count/flow/quadrant metrics must be byte-identical after queue growth.
    assert after_quadrant.total == before_quadrant.total
    assert after_quadrant.items == before_quadrant.items
    assert after_institutions.total == before_institutions.total
    assert after_institutions.items == before_institutions.items
    assert after_stock.total == before_stock.total
    assert after_counts["publishable_count"] == before_counts["publishable_count"]
    assert after_counts["total_classified"] == before_counts["total_classified"]
    assert after_counts["review_required_count"] == before_counts["review_required_count"] + 2
    # Queue-only stock codes must never appear in the quadrant.
    assert {row["stock_code"] for row in after_quadrant.items}.isdisjoint({"600009.SH", "600010.SH"})
    for item in after_quadrant.items:
        assert item["observed_market_value"] in {1000.0, 300.0, 2000.0}


def test_institution_types_meta_lists_authoritative_quality_filters(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)

    meta = get_institution_types(config, period="2026Q1")["meta"]
    codes = [item["code"] for item in meta["qualities"]]
    # Only PUBLISHABLE is advertised to UI dropdowns; explicit confidence codes
    # stay valid API values (covered by the dispatch tests) but are not advertised.
    assert codes == ["PUBLISHABLE"]
    for queue_code in QUEUE_ONLY_QUALITY_CODES:
        assert queue_code not in codes


def test_endpoints_without_quality_filter_keep_legacy_behavior(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)

    institutions = get_institutions(config, period="2026Q1", page_size=500)
    assert institutions.total == 4
    assert institutions.applied_filters["quality"] is None
    assert {item["institution_id"] for item in institutions.items} == {
        "public-1",
        "social-v1",
        "MANAGER:public manager",
        "pension-manager",
    }

    quadrant = get_institution_quadrant(config, period="2026Q1", page_size=500)
    assert quadrant.total == 3
    assert {item["classification_quality"] for item in quadrant.items} == {"MEDIUM", "LOW"}

    stock = get_stock_institutions(config, "600001", period="2026Q1")
    assert stock.total == 2

    exported = export_institution_view(config, view="institution", period="2026Q1", page_size=500)
    assert exported.total == institutions.total

    quality = get_institution_quality(config)
    assert quality["total_classified"] == 3
    assert quality["publishable_count"] == 3
    assert quality["review_required_count"] == 0
    assert quality["classification_queue"]["total"] == 0
    assert quality["queue"] == []
