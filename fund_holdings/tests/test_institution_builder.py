from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import duckdb
import pytest

from fund_holdings.institution_builder import build_institution_sidecar
from fund_holdings.institution_config import InstitutionConfigError, load_institution_config, sha256_file
from fund_holdings.institutions import InstitutionSubtype, TRUTH_TABLE


FIXTURE = Path(__file__).parent / "fixtures" / "institutions" / "builder_cases.json"
COMPANY_COLUMNS = (
    "report_period_end",
    "stock_code",
    "stock_name",
    "holder_name",
    "holder_name_normalized",
    "source_endpoint",
    "announcement_version",
    "vehicle_id",
    "institution_class",
    "institution_subtype",
    "manager_id",
    "manager_name",
    "hold_amount",
    "market_value",
    "pagination_complete",
    "request_period_matched",
    "latest_valid",
    "unit_status",
    "denominator_status",
    "account_id",
    "accounts_disjoint",
)


def _cases() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _write_base(path: Path) -> None:
    public_row = _cases()["public_rows"][0]
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE SCHEMA meta")
        connection.execute("CREATE TABLE meta.schema_version AS SELECT 'base-run' AS run_id, '2.1.0' AS schema_version")
        connection.execute(
            "CREATE TABLE meta.run_manifest AS "
            "SELECT 'base-run' AS run_id, '2.1.0' AS schema_version, 'PASSED' AS status, "
            "'2026-07-20T00:00:00Z' AS completed_at"
        )
        connection.execute("CREATE SCHEMA core")
        connection.execute(
            """
            CREATE TABLE core.fact_product_stock_disclosure (
                run_id VARCHAR, schema_version VARCHAR, product_id VARCHAR, product_name VARCHAR,
                representative_share_code VARCHAR, representative_share_name VARCHAR, stock_code VARCHAR,
                stock_name VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR, report_period_end DATE,
                shares DOUBLE, market_value DOUBLE, fund_manager VARCHAR, fund_company_namespace VARCHAR,
                fund_type VARCHAR
            )
            """
        )
        connection.execute(
            "INSERT INTO core.fact_product_stock_disclosure VALUES "
            "('base-run', '2.1.0', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                public_row["product_id"],
                public_row["product_name"],
                public_row["representative_share_code"],
                public_row["representative_share_name"],
                public_row["stock_code"],
                public_row["stock_name"],
                public_row["industry_l2_name"],
                public_row["concept_tags"],
                public_row["report_period_end"],
                public_row["shares"],
                public_row["market_value"],
                public_row["fund_manager"],
                "Public Fund Management",
                public_row["fund_type"],
            ],
        )
        connection.execute(
            """
            CREATE TABLE core.dim_fund_product (
                run_id VARCHAR, schema_version VARCHAR, product_id VARCHAR,
                fund_company_namespace VARCHAR, fund_manager VARCHAR
            )
            """
        )
        connection.execute(
            "INSERT INTO core.dim_fund_product VALUES "
            "('base-run', '2.1.0', ?, 'Public Fund Management', 'Public Manager Registry')",
            [public_row["product_id"]],
        )
        connection.execute("CREATE SCHEMA mart")
        connection.execute(
            """
            CREATE TABLE mart.fact_full_transition (
                run_id VARCHAR, schema_version VARCHAR, report_period_end DATE,
                stock_code VARCHAR, product_id VARCHAR, action VARCHAR
            )
            """
        )
        connection.execute(
            "INSERT INTO mart.fact_full_transition VALUES ('base-run', '2.1.0', ?, ?, ?, ?)",
            [public_row["report_period_end"], public_row["stock_code"], public_row["product_id"], "reduce"],
        )
        connection.execute(
            """
            CREATE TABLE mart.fact_top10_transition (
                run_id VARCHAR, schema_version VARCHAR, report_period_end DATE,
                stock_code VARCHAR, product_id VARCHAR, action VARCHAR
            )
            """
        )
        connection.execute(
            "INSERT INTO mart.fact_top10_transition VALUES ('base-run', '2.1.0', ?, ?, ?, ?)",
            [public_row["report_period_end"], public_row["stock_code"], public_row["product_id"], public_row["action"]],
        )
        connection.execute("CREATE SCHEMA presentation")
        connection.execute(
            """
            CREATE TABLE presentation.stock_quadrant (
                run_id VARCHAR, schema_version VARCHAR, report_period_end DATE, stock_code VARCHAR,
                net_breadth_product BIGINT, x_product BIGINT, net_observed_capital_flow_qfq DOUBLE,
                top10_disclosed_shares_pct_circulating_shares DOUBLE,
                net_breadth_product_qoq_delta BIGINT, net_breadth_product_yoy_delta BIGINT,
                net_observed_capital_flow_qfq_qoq_delta DOUBLE,
                net_observed_capital_flow_qfq_yoy_delta DOUBLE,
                report_period_return_pct DOUBLE, report_period_yoy_return_pct DOUBLE,
                announcement_interval_return_pct DOUBLE, report_period_price_trade_date DATE,
                report_period_raw_close DOUBLE, report_period_qfq_close DOUBLE,
                report_period_qfq_anchor_date DATE, report_period_price_source VARCHAR,
                report_period_price_null_reason VARCHAR, price_observation_type VARCHAR,
                price_is_derived BOOLEAN
            )
            """
        )
        connection.execute(
            "INSERT INTO presentation.stock_quadrant VALUES ("
            + ", ".join("?" for _ in range(23))
            + ")",
            [
                "base-run",
                "2.1.0",
                public_row["report_period_end"],
                public_row["stock_code"],
                public_row["net_breadth_product"],
                public_row["net_breadth_product"],
                public_row["net_observed_capital_flow_qfq"],
                public_row["top10_disclosed_shares_pct_circulating_shares"],
                public_row["net_breadth_product_qoq_delta"],
                public_row["net_breadth_product_yoy_delta"],
                public_row["net_observed_capital_flow_qfq_qoq_delta"],
                public_row["net_observed_capital_flow_qfq_yoy_delta"],
                public_row["report_period_return_pct"],
                public_row["report_period_yoy_return_pct"],
                public_row["announcement_interval_return_pct"],
                public_row["report_period_price_trade_date"],
                public_row["report_period_raw_close"],
                public_row["report_period_qfq_close"],
                public_row["report_period_qfq_anchor_date"],
                public_row["report_period_price_source"],
                public_row["report_period_price_null_reason"],
                public_row["price_observation_type"],
                public_row["price_is_derived"],
            ],
        )


def _write_company_parquet(path: Path, rows: list[dict]) -> None:
    values = [tuple(row[column] for column in COMPANY_COLUMNS) for row in rows]
    with duckdb.connect() as connection:
        column_sql = ", ".join(
            (
                "report_period_end DATE",
                "stock_code VARCHAR",
                "stock_name VARCHAR",
                "holder_name VARCHAR",
                "holder_name_normalized VARCHAR",
                "source_endpoint VARCHAR",
                "announcement_version VARCHAR",
                "vehicle_id VARCHAR",
                "institution_class VARCHAR",
                "institution_subtype VARCHAR",
                "manager_id VARCHAR",
                "manager_name VARCHAR",
                "hold_amount DOUBLE",
                "market_value DOUBLE",
                "pagination_complete BOOLEAN",
                "request_period_matched BOOLEAN",
                "latest_valid BOOLEAN",
                "unit_status VARCHAR",
                "denominator_status VARCHAR",
                "account_id VARCHAR",
                "accounts_disjoint BOOLEAN",
            )
        )
        connection.execute(f"CREATE TABLE normalized_company ({column_sql})")
        connection.executemany(
            "INSERT INTO normalized_company VALUES (" + ", ".join("?" for _ in COMPANY_COLUMNS) + ")",
            values,
        )
        connection.execute("COPY normalized_company TO ? (FORMAT PARQUET)", [str(path)])


def _write_coverage_parquet(path: Path, rows: list[tuple] | None = None) -> None:
    rows = rows or [
        ("top10_holders", "COMPANY_TOP10_HOLDERS", "COMPANY_TOP10_TOTAL", "600001.SH", "2025-12-31", "2025-12-31", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 2, "total-2025q4.json", "a" * 64),
        ("top10_holders", "COMPANY_TOP10_HOLDERS", "COMPANY_TOP10_TOTAL", "600001.SH", "2026-03-31", "2026-03-31", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 4, "total-2026q1.json", "b" * 64),
        ("top10_floatholders", "COMPANY_TOP10_FLOAT_HOLDERS", "COMPANY_TOP10_FLOAT", "600001.SH", "2025-12-31", None, "EMPTY_PROVIDER_RESPONSE", True, False, False, "UNKNOWN", "UNKNOWN", 0, "float-2025q4.json", "c" * 64),
        ("top10_floatholders", "COMPANY_TOP10_FLOAT_HOLDERS", "COMPANY_TOP10_FLOAT", "600001.SH", "2026-03-31", "2026-03-31", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 2, "float-2026q1.json", "d" * 64),
    ]
    with duckdb.connect() as connection:
        connection.execute(
            """
            CREATE TABLE coverage (
                source_endpoint VARCHAR, disclosure_scope VARCHAR, disclosure_scope_family VARCHAR,
                stock_code VARCHAR, requested_period VARCHAR, provider_returned_period VARCHAR,
                status VARCHAR, pagination_complete BOOLEAN, request_period_matched BOOLEAN,
                latest_valid BOOLEAN, unit_status VARCHAR, denominator_status VARCHAR,
                row_count BIGINT, ledger_path VARCHAR, ledger_sha256 VARCHAR
            )
            """
        )
        connection.executemany(
            "INSERT INTO coverage VALUES (" + ", ".join("?" for _ in range(15)) + ")",
            rows,
        )
        connection.execute("COPY coverage TO ? (FORMAT PARQUET)", [str(path)])


def _write_canonical_company_parquet(path: Path, *, quarantine: bool = False) -> None:
    with duckdb.connect() as connection:
        connection.execute(
            """
            CREATE TABLE canonical AS
                SELECT 'canonical-row-1' AS source_row_id,
                       'ledger/page-1.json' AS source_page_path,
                       repeat('e', 64) AS source_page_response_sha256,
                       repeat('f', 64) AS source_page_file_sha256,
                       'top10_floatholders' AS source_endpoint,
                       'COMPANY_TOP10_FLOAT_HOLDERS' AS disclosure_scope,
                       '600001.SH' AS stock_code, '2026-03-31' AS requested_period,
                       '2026-03-31' AS provider_returned_period, DATE '2026-04-20' AS announcement_date,
                       'v1' AS announcement_version_key, 'Canonical Pension' AS holder_name_raw,
                       'Canonical Pension' AS holder_name_normalized, 'institution' AS holder_type_raw,
                       90.0 AS hold_amount, 1.2 AS hold_ratio, 'TOTAL_SHARE_CAPITAL' AS hold_ratio_denominator,
                       1.5 AS hold_float_ratio, 'FLOATING_SHARE_CAPITAL' AS hold_float_ratio_denominator,
                       TRUE AS pagination_complete, TRUE AS latest_valid, 'CLEAR' AS unit_status,
                       'CLEAR' AS denominator_status, 'canonical-social' AS vehicle_id,
                       'canonical-social' AS entity_id, 'SOCIAL_PENSION' AS institution_class,
                       'NATIONAL_SOCIAL_SECURITY_PORTFOLIO' AS institution_subtype,
                       'EXACT_REGISTRY' AS classification_confidence, 'p2-canonical' AS classifier_rule_version,
                       'NOT_REQUIRED' AS manual_review_status, 'canonical-account' AS account_id,
                       TRUE AS accounts_disjoint, 'canonical-manager' AS manager_id,
                       'Canonical Manager' AS manager_name,
                       CASE WHEN ? THEN 'P2_FORCED_QUARANTINE' ELSE NULL END::VARCHAR AS quarantine_reason
            """,
            [quarantine],
        )
        connection.execute("COPY canonical TO ? (FORMAT PARQUET)", [str(path)])


def _write_config(tmp_path: Path, *, base_sha256: str) -> Path:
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
base_sha256 = "{base_sha256}"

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
    return config_path


def _sidecar_config(tmp_path: Path, *, company_rows: list[dict] | None) -> tuple[object, Path, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    base_path = tmp_path / "base.duckdb"
    _write_base(base_path)
    normalized_dir = tmp_path / "normalized"
    normalized_dir.mkdir()
    if company_rows is not None:
        _write_company_parquet(normalized_dir / "company_holders.parquet", company_rows)
        _write_coverage_parquet(normalized_dir / "institution_holder_coverage.parquet")
    base_hash = sha256_file(base_path)
    return load_institution_config(_write_config(tmp_path, base_sha256=base_hash)), base_path, base_hash


def test_sidecar_build_is_atomic_public_only_and_preserves_v21_facts(tmp_path: Path) -> None:
    config, base_path, base_hash = _sidecar_config(tmp_path, company_rows=None)

    result = build_institution_sidecar(config, "public-only")

    assert result["status"] == "PASSED"
    assert result["release_status"] == "PUBLIC_ONLY"
    assert result["base_sha256"] == base_hash == sha256_file(base_path)
    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT table_schema || '.' || table_name FROM information_schema.tables WHERE table_type = 'BASE TABLE'"
            ).fetchall()
        }
        assert {
            "meta.institution_schema_version",
            "meta.institution_run_manifest",
            "meta.base_warehouse_reference",
            "dim.institution_entity",
            "dim.investment_vehicle",
            "dim.holder_alias",
            "bridge.vehicle_party_role",
            "fact.holder_disclosure_observation",
            "fact.observed_institution_position",
            "fact.institution_scope_event",
            "audit.institution_classification_evidence",
            "audit.institution_dedup_conflict",
            "quality.institution_classification_queue",
            "mart.stock_institution_period",
            "mart.institution_stock_period",
            "mart.institution_industry_period",
            "mart.institution_class_period",
            "presentation.institution_quadrant",
            "presentation.stock_institution_timeline",
            "presentation.institution_reverse_lookup",
            "presentation.institution_quality_summary",
        }.issubset(tables)
        assert connection.execute(
            "SELECT vehicle_id, representative_share_code, observed_shares, observed_market_value, "
            "position_action, action_evidence_source, classification_confidence "
            "FROM fact.observed_institution_position"
        ).fetchall() == [
            ("public-product-1", "000001.OF", 100.0, 1000.0, "ADD", "V21_TOP10_TRANSITION", "RULE_HIGH")
        ]
        assert connection.execute(
            "SELECT entity_id, institution_subtype, is_active_secondary_market "
            "FROM fact.observed_institution_position"
        ).fetchone() == ("public-product-1", "ACTIVE_PUBLIC_FUND", True)
        assert connection.execute(
            "SELECT net_breadth, observed_net_capital_change, ownership_float_ratio, x, y, "
            "net_breadth_product_qoq_delta, report_period_qfq_close "
            "FROM presentation.institution_quadrant"
        ).fetchone() == (4, 880.0, 0.025, 4, 880.0, 2, 9.8)
        assert connection.execute("SELECT count(*) FROM meta.base_warehouse_reference").fetchone()[0] == 1
        assert connection.execute("SELECT status, release_status FROM meta.institution_run_manifest").fetchone() == (
            "PASSED",
            "PUBLIC_ONLY",
        )


def test_company_position_requires_complete_matching_coverage_proof(tmp_path: Path) -> None:
    config, _, _ = _sidecar_config(tmp_path, company_rows=_cases()["company_rows"])
    _write_coverage_parquet(
        config.normalized_dir / "institution_holder_coverage.parquet",
        rows=[
            (
                "top10_holders",
                "COMPANY_TOP10_HOLDERS",
                "COMPANY_TOP10_TOTAL",
                "600001.SH",
                "2026-03-31",
                "2026-03-31",
                "PARTIAL",
                False,
                True,
                True,
                "CLEAR",
                "CLEAR",
                4,
                "partial.json",
                "p" * 64,
            )
        ],
    )

    build_institution_sidecar(config, "coverage-proof-required")

    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        assert connection.execute(
            "SELECT count(*) FROM fact.observed_institution_position "
            "WHERE source_authority = 'COMPANY_HOLDER_OBSERVATION'"
        ).fetchone() == (0,)
        assert connection.execute(
            "SELECT is_quarantined, quarantine_reason FROM fact.holder_disclosure_observation "
            "WHERE vehicle_id = 'social-114' AND report_period_end = DATE '2026-03-31' "
            "AND source_endpoint = 'top10_holders' ORDER BY holder_observation_id LIMIT 1"
        ).fetchone() == (True, "MISSING_COMPLETE_COVERAGE_PROOF")


def test_public_manager_falls_back_to_company_namespace_without_allocating_position_amount(tmp_path: Path) -> None:
    base_path = tmp_path / "base.duckdb"
    _write_base(base_path)
    with duckdb.connect(str(base_path)) as connection:
        connection.execute(
            "UPDATE core.fact_product_stock_disclosure "
            "SET fund_manager = NULL, fund_company_namespace = NULL"
        )
        connection.execute("UPDATE core.dim_fund_product SET fund_manager = NULL")
        connection.execute(
            "INSERT INTO core.dim_fund_product VALUES "
            "('base-run', '2.1.0', 'unrelated-public-product', "
            "'Unrelated Fund Management', NULL)"
        )
    base_hash = sha256_file(base_path)
    config = load_institution_config(_write_config(tmp_path, base_sha256=base_hash))

    build_institution_sidecar(config, "manager-namespace-fallback")

    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        assert connection.execute(
            "SELECT party_entity_id, party_name, party_role FROM bridge.vehicle_party_role "
            "WHERE vehicle_id = 'public-product-1' AND party_role = 'MANAGER'"
        ).fetchone() == ("MANAGER:public fund management", "Public Fund Management", "MANAGER")
        assert connection.execute(
            "SELECT entity_id, entity_kind FROM dim.institution_entity "
            "WHERE entity_id = 'MANAGER:public fund management'"
        ).fetchone() == ("MANAGER:public fund management", "MANAGER")
        assert connection.execute(
            "SELECT observed_shares, observed_market_value FROM fact.observed_institution_position "
            "WHERE vehicle_id = 'public-product-1'"
        ).fetchone() == (100.0, 1000.0)
        assert connection.execute(
            "SELECT vehicle_count, manager_count FROM mart.stock_institution_period "
            "WHERE disclosure_scope_family = 'PUBLIC_FUND'"
        ).fetchone() == (1, 1)


def test_public_subtype_rules_populate_active_and_chinese_index_without_exact_confidence(tmp_path: Path) -> None:
    base_path = tmp_path / "base.duckdb"
    _write_base(base_path)
    with duckdb.connect(str(base_path)) as connection:
        connection.executemany(
            "INSERT INTO core.fact_product_stock_disclosure VALUES "
            "('base-run', '2.1.0', ?, ?, ?, ?, ?, ?, ?, ?, DATE '2026-03-31', ?, ?, NULL, ?, ?)",
            [
                (
                    "public-index-1",
                    "\u4e2d\u8bc1\u79d1\u6280\u6307\u6570\u589e\u5f3a",
                    "000002.OF",
                    "\u4e2d\u8bc1\u79d1\u6280\u6307\u6570\u589e\u5f3aA",
                    "600002.SH",
                    "Index Stock",
                    "Software",
                    "AI",
                    50.0,
                    500.0,
                    "Index Asset Management",
                    "\u6307\u6570\u578b",
                ),
                (
                    "public-active-zh-1",
                    "\u6210\u957f\u4f18\u9009\u6df7\u5408",
                    "000003.OF",
                    "\u6210\u957f\u4f18\u9009\u6df7\u5408A",
                    "600003.SH",
                    "Active Stock",
                    "Software",
                    "AI",
                    40.0,
                    400.0,
                    "Active Asset Management",
                    "\u6df7\u5408\u578b",
                ),
            ],
        )
        connection.executemany(
            "INSERT INTO mart.fact_top10_transition VALUES "
            "('base-run', '2.1.0', DATE '2026-03-31', ?, ?, 'add')",
            [("600002.SH", "public-index-1"), ("600003.SH", "public-active-zh-1")],
        )
    base_hash = sha256_file(base_path)
    config = load_institution_config(_write_config(tmp_path, base_sha256=base_hash))

    build_institution_sidecar(config, "public-subtype-rules")

    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        rows = connection.execute(
            "SELECT vehicle_id, institution_subtype, classification_confidence "
            "FROM fact.observed_institution_position WHERE vehicle_id IN ('public-index-1', 'public-active-zh-1') "
            "ORDER BY vehicle_id"
        ).fetchall()
    assert rows == [
        ("public-active-zh-1", "ACTIVE_PUBLIC_FUND", "RULE_HIGH"),
        ("public-index-1", "INDEX_ETF_PUBLIC_FUND", "RULE_HIGH"),
    ]


def test_public_actions_use_top10_only_for_q1_q3_and_full_only_for_q2_q4(tmp_path: Path) -> None:
    base_path = tmp_path / "base.duckdb"
    _write_base(base_path)
    with duckdb.connect(str(base_path)) as connection:
        connection.execute(
            "INSERT INTO core.fact_product_stock_disclosure VALUES "
            "('base-run', '2.1.0', 'public-product-q4', 'Q4 Active Fund', '000004.OF', "
            "'Q4 Active Fund A', '600004.SH', 'Q4 Stock', 'Software', 'AI', DATE '2025-12-31', "
            "80.0, 800.0, NULL, 'Q4 Fund Management', 'Active Equity Fund')"
        )
        connection.execute(
            "INSERT INTO mart.fact_full_transition VALUES "
            "('base-run', '2.1.0', DATE '2025-12-31', '600004.SH', 'public-product-q4', 'add')"
        )
        connection.execute(
            "INSERT INTO mart.fact_top10_transition VALUES "
            "('base-run', '2.1.0', DATE '2025-12-31', '600004.SH', 'public-product-q4', 'reduce')"
        )
    base_hash = sha256_file(base_path)
    config = load_institution_config(_write_config(tmp_path, base_sha256=base_hash))

    build_institution_sidecar(config, "quarterly-action-separation")

    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        rows = connection.execute(
            "SELECT report_period_end, vehicle_id, position_action, action_evidence_source "
            "FROM fact.observed_institution_position "
            "WHERE vehicle_id IN ('public-product-1', 'public-product-q4') "
            "ORDER BY report_period_end, vehicle_id"
        ).fetchall()
    assert rows == [
        (date(2025, 12, 31), "public-product-q4", "ADD", "V21_FULL_TRANSITION"),
        (date(2026, 3, 31), "public-product-1", "ADD", "V21_TOP10_TRANSITION"),
    ]


def test_period_boundary_keeps_2022q4_as_lag_input_only_and_excludes_q2(tmp_path: Path) -> None:
    """The baseline may drive Q1 deltas, but it is not a released period."""

    base_path = tmp_path / "base.duckdb"
    _write_base(base_path)
    with duckdb.connect(str(base_path)) as connection:
        connection.execute(
            """
            INSERT INTO core.fact_product_stock_disclosure VALUES
                ('base-run', '2.1.0', 'public-product-1', 'Lag Fund', '000001.OF',
                 'Lag Fund A', '600001.SH', 'Example Stock', 'Software', 'AI',
                 DATE '2022-12-31', 80.0, 800.0, NULL, 'Public Fund Management', 'Active Equity Fund'),
                ('base-run', '2.1.0', 'public-product-1', 'Q1 Fund', '000001.OF',
                 'Q1 Fund A', '600001.SH', 'Example Stock', 'Software', 'AI',
                 DATE '2023-03-31', 120.0, 1200.0, NULL, 'Public Fund Management', 'Active Equity Fund'),
                ('base-run', '2.1.0', 'q2-sentinel', 'Q2 Sentinel', '000002.OF',
                 'Q2 Sentinel A', '600002.SH', 'Q2 Stock', 'Software', 'AI',
                 DATE '2026-06-30', 999.0, 9999.0, NULL, 'Public Fund Management', 'Active Equity Fund')
            """
        )
        connection.execute(
            """
            INSERT INTO mart.fact_top10_transition VALUES
                ('base-run', '2.1.0', DATE '2023-03-31', '600001.SH', 'public-product-1', 'add')
            """
        )
        # The Q1 metric is derived using the baseline, so the published row must
        # retain its QoQ value even though the baseline itself is not published.
        connection.execute(
            """
            INSERT INTO presentation.stock_quadrant
            SELECT run_id, schema_version, DATE '2022-12-31', stock_code,
                   net_breadth_product, x_product, net_observed_capital_flow_qfq,
                   top10_disclosed_shares_pct_circulating_shares,
                   net_breadth_product_qoq_delta, net_breadth_product_yoy_delta,
                   net_observed_capital_flow_qfq_qoq_delta,
                   net_observed_capital_flow_qfq_yoy_delta,
                   report_period_return_pct, report_period_yoy_return_pct,
                   announcement_interval_return_pct, report_period_price_trade_date,
                   report_period_raw_close, report_period_qfq_close,
                   report_period_qfq_anchor_date, report_period_price_source,
                   report_period_price_null_reason, price_observation_type, price_is_derived
            FROM presentation.stock_quadrant
            WHERE report_period_end = DATE '2026-03-31'
            """
        )
        connection.execute(
            """
            INSERT INTO presentation.stock_quadrant
            SELECT run_id, schema_version, DATE '2023-03-31', stock_code,
                   7, 7, 700.0, top10_disclosed_shares_pct_circulating_shares,
                   5, net_breadth_product_yoy_delta, 500.0,
                   net_observed_capital_flow_qfq_yoy_delta,
                   report_period_return_pct, report_period_yoy_return_pct,
                   announcement_interval_return_pct, report_period_price_trade_date,
                   report_period_raw_close, report_period_qfq_close,
                   report_period_qfq_anchor_date, report_period_price_source,
                   report_period_price_null_reason, price_observation_type, price_is_derived
            FROM presentation.stock_quadrant
            WHERE report_period_end = DATE '2026-03-31'
            """
        )
    config = load_institution_config(_write_config(tmp_path, base_sha256=sha256_file(base_path)))

    build_institution_sidecar(config, "period-boundary")

    formal_relations = (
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
    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        for relation in formal_relations:
            periods = {
                row[0]
                for row in connection.execute(
                    f"SELECT DISTINCT report_period_end FROM {relation} WHERE report_period_end IS NOT NULL"
                ).fetchall()
            }
            assert date(2022, 12, 31) not in periods, relation
            assert date(2026, 6, 30) not in periods, relation
            assert periods <= set(config.published_period_ends), relation

        assert connection.execute(
            "SELECT position_action, action_evidence_source "
            "FROM fact.observed_institution_position "
            "WHERE report_period_end = DATE '2023-03-31' AND vehicle_id = 'public-product-1'"
        ).fetchone() == ("ADD", "V21_TOP10_TRANSITION")
        assert connection.execute(
            "SELECT net_breadth_product_qoq_delta, net_observed_capital_flow_qfq_qoq_delta "
            "FROM presentation.institution_quadrant "
            "WHERE report_period_end = DATE '2023-03-31' AND stock_code = '600001.SH'"
        ).fetchone() == (5, 500.0)
        assert connection.execute(
            "SELECT max(report_period_end), count(*) FILTER (WHERE report_period_end > DATE '2026-03-31') "
            "FROM presentation.institution_quadrant"
        ).fetchone() == (date(2026, 3, 31), 0)


def test_company_evidence_deduplicates_quarantines_and_keeps_scope_separate(tmp_path: Path) -> None:
    config, _, _ = _sidecar_config(tmp_path, company_rows=_cases()["company_rows"])

    result = build_institution_sidecar(config, "company-evidence")

    assert result["release_status"] == "WITH_COMPANY_EVIDENCE"
    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        assert connection.execute(
            "SELECT observed_shares, observed_market_value FROM fact.observed_institution_position "
            "WHERE vehicle_id = 'social-114' AND report_period_end = DATE '2026-03-31'"
        ).fetchone() == (120.0, 3000.0)
        assert connection.execute(
            "SELECT count(*), count(DISTINCT disclosure_scope_family) "
            "FROM fact.holder_disclosure_observation WHERE vehicle_id = 'social-114' "
            "AND report_period_end = DATE '2026-03-31'"
        ).fetchone() == (3, 2)
        assert connection.execute(
            "SELECT count(*) FROM fact.observed_institution_position "
            "WHERE vehicle_id = 'public-product-1'"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT is_external_institution, is_active_secondary_market FROM fact.observed_institution_position "
            "WHERE vehicle_id = 'employee-plan-1'"
        ).fetchone() == (False, False)
        assert connection.execute(
            "SELECT manager_count, vehicle_count, observed_market_value FROM mart.stock_institution_period "
            "WHERE report_period_end = DATE '2026-03-31' AND institution_class = 'SOCIAL_PENSION' "
            "AND observed_market_value IS NOT NULL"
        ).fetchone() == (2, 1, 3000.0)
        assert connection.execute(
            "SELECT vehicle_count, manager_count, observed_market_value FROM mart.stock_institution_period "
            "WHERE report_period_end = DATE '2026-03-31' AND institution_class = 'SOCIAL_PENSION' "
            "AND disclosure_scope_family = 'COMPANY_TOP10_FLOAT'"
        ).fetchone() == (1, 2, None)
        assert connection.execute(
            "SELECT scope_event, scope_comparable FROM fact.institution_scope_event "
            "WHERE vehicle_id = 'social-114' AND report_period_end = DATE '2026-03-31' "
            "AND disclosure_scope_family = 'COMPANY_TOP10_TOTAL'"
        ).fetchone() == ("CONTINUED_TOP10", True)
        assert connection.execute(
            "SELECT scope_event FROM fact.institution_scope_event "
            "WHERE vehicle_id = 'social-exit' AND report_period_end = DATE '2026-03-31' "
            "AND disclosure_scope_family = 'COMPANY_TOP10_TOTAL'"
        ).fetchone() == ("EXITED_TOP10",)
        assert connection.execute(
            "SELECT count(*) FROM fact.observed_institution_position "
            "WHERE vehicle_id = 'social-exit' AND report_period_end = DATE '2026-03-31'"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT count(*) FROM fact.observed_institution_position "
            "WHERE source_authority = 'COMPANY_HOLDER_OBSERVATION' AND position_action <> 'UNKNOWN'"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT count(*) FROM quality.institution_classification_queue WHERE queue_reason = 'UNRESOLVED_VEHICLE'"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT count(*) FROM audit.institution_dedup_conflict WHERE conflict_type = 'PUBLIC_FUND_V21_AUTHORITY'"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT vehicle_id, entity_id FROM fact.holder_disclosure_observation "
            "WHERE institution_class = 'PUBLIC_FUND'"
        ).fetchone() == ("public-product-1", "public-product-1")
        assert connection.execute(
            "SELECT position_action FROM fact.observed_institution_position "
            "WHERE vehicle_id = 'public-product-1' AND report_period_end = DATE '2026-03-31'"
        ).fetchone() == ("ADD",)
        assert connection.execute(
            "SELECT scope_event, scope_comparable FROM fact.institution_scope_event "
            "WHERE vehicle_id = 'public-product-1' AND disclosure_scope_family = 'COMPANY_TOP10_FLOAT'"
        ).fetchone() == ("SCOPE_NOT_COMPARABLE", False)
        assert connection.execute(
            "SELECT count(*) FROM bridge.vehicle_party_role r "
            "LEFT JOIN dim.institution_entity e ON e.run_id = r.run_id AND e.entity_id = r.party_entity_id "
            "WHERE e.entity_id IS NULL"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT net_breadth, observed_net_capital_change, y, entered_scope_vehicle_count, "
            "exited_scope_vehicle_count FROM presentation.institution_quadrant "
            "WHERE disclosure_scope_family = 'COMPANY_TOP10_TOTAL' "
            "AND institution_class = 'SOCIAL_PENSION' AND report_period_end = DATE '2026-03-31'"
        ).fetchone() == (None, None, None, 0, 1)


def test_canonical_p2_columns_and_quarantine_are_consumed_as_distinct_evidence(tmp_path: Path) -> None:
    config, _, _ = _sidecar_config(tmp_path, company_rows=None)
    _write_canonical_company_parquet(config.normalized_dir / "top10_floatholders.parquet")
    _write_canonical_company_parquet(
        config.normalized_dir / "institution_holder_quarantine.parquet",
        quarantine=True,
    )
    _write_coverage_parquet(
        config.normalized_dir / "institution_holder_coverage.parquet",
        rows=[
            ("top10_floatholders", "COMPANY_TOP10_FLOAT_HOLDERS", "COMPANY_TOP10_FLOAT", "600001.SH", "2025-12-31", None, "EMPTY_PROVIDER_RESPONSE", True, False, False, "UNKNOWN", "UNKNOWN", 0, "empty.json", "1" * 64),
            ("top10_floatholders", "COMPANY_TOP10_FLOAT_HOLDERS", "COMPANY_TOP10_FLOAT", "600001.SH", "2026-03-31", "2026-03-31", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 1, "complete.json", "2" * 64),
        ],
    )

    result = build_institution_sidecar(config, "canonical-p2")

    assert result["normalized_parquet_count"] == 3
    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        assert connection.execute(
            "SELECT observed_shares, reported_ownership_ratio, ratio_denominator_definition, "
            "source_page_path, source_page_response_sha256, disclosure_scope_family "
            "FROM fact.holder_disclosure_observation WHERE NOT is_quarantined"
        ).fetchone() == (
            90.0,
            1.5,
            "FLOATING_SHARE_CAPITAL",
            "ledger/page-1.json",
            "e" * 64,
            "COMPANY_TOP10_FLOAT",
        )
        assert connection.execute(
            "SELECT count(*), min(quarantine_reason) FROM fact.holder_disclosure_observation WHERE is_quarantined"
        ).fetchone() == (1, "P2_FORCED_QUARANTINE")
        assert connection.execute(
            "SELECT count(*), sum(observed_shares) FROM fact.observed_institution_position "
            "WHERE vehicle_id = 'canonical-social'"
        ).fetchone() == (1, 90.0)
        assert connection.execute(
            "SELECT scope_event, scope_comparable FROM fact.institution_scope_event "
            "WHERE vehicle_id = 'canonical-social'"
        ).fetchone() == ("SCOPE_NOT_COMPARABLE", False)
        assert connection.execute(
            "SELECT ownership_float_ratio, observed_net_capital_change, y "
            "FROM presentation.institution_quadrant "
            "WHERE report_period_end = DATE '2026-03-31' "
            "AND disclosure_scope_family = 'COMPANY_TOP10_FLOAT'"
        ).fetchone() == (0.015, None, None)


def test_builder_taxonomy_rows_match_every_p1_subtype(tmp_path: Path) -> None:
    config, _, _ = _sidecar_config(tmp_path, company_rows=None)
    build_institution_sidecar(config, "taxonomy-truth")

    with duckdb.connect(str(config.output_db), read_only=True) as connection:
        rows = {
            row[0]: row[1:]
            for row in connection.execute(
                "SELECT institution_subtype, institution_class, is_external_institution, "
                "is_long_term_capital, is_active_secondary_market, "
                "is_employee_internal_capital, is_count_eligible "
                "FROM staging.institution_taxonomy"
            ).fetchall()
        }
    assert set(rows) == {subtype.value for subtype in InstitutionSubtype}
    for subtype in InstitutionSubtype:
        entry = TRUTH_TABLE[subtype]
        assert rows[subtype.value] == (
            entry.top_class.value,
            entry.flags.is_external_institution,
            entry.flags.is_long_term_capital,
            entry.flags.is_active_secondary_market,
            entry.flags.is_employee_internal_capital,
            entry.flags.is_count_eligible,
        )


def test_typed_config_rejects_changed_base_hash_and_failed_build_does_not_publish(tmp_path: Path) -> None:
    config, base_path, _ = _sidecar_config(tmp_path, company_rows=None)
    with base_path.open("ab") as handle:
        handle.write(b"changed")
    with pytest.raises(InstitutionConfigError, match="changed after"):
        build_institution_sidecar(config, "changed-base")

    clean_config, _, _ = _sidecar_config(tmp_path / "invalid", company_rows=None)
    (clean_config.normalized_dir / "invalid.parquet").write_bytes(b"not a parquet")
    with pytest.raises(Exception):
        build_institution_sidecar(clean_config, "invalid-source")
    assert not clean_config.output_db.exists()
