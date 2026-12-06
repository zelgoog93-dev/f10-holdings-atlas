from __future__ import annotations

import tomllib
from datetime import date
from pathlib import Path

import duckdb
import pytest

from fund_holdings import builder, builder_publish, config, normalization


Q1_PUBLISHED_PERIODS = (
    "2023-03-31",
    "2023-06-30",
    "2023-09-30",
    "2023-12-31",
    "2024-03-31",
    "2024-06-30",
    "2024-09-30",
    "2024-12-31",
    "2025-03-31",
    "2025-06-30",
    "2025-09-30",
    "2025-12-31",
    "2026-03-31",
)
FULL_DISCLOSURE_PERIODS = (
    "2022-12-31",
    "2023-06-30",
    "2023-12-31",
    "2024-06-30",
    "2024-12-31",
    "2025-06-30",
    "2025-12-31",
)


def _toml_dates(values: tuple[str, ...]) -> str:
    return ", ".join(f'"{value}"' for value in values)


def _write_release_config(
    tmp_path: Path,
    *,
    max_period_end: str,
    max_period_label: str,
    release_status: str | None,
    full_disclosure_period_ends: tuple[str, ...] | None,
) -> Path:
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    with duckdb.connect(str(tmp_path / "legacy.duckdb")):
        pass
    (tmp_path / "market").mkdir()
    published = Q1_PUBLISHED_PERIODS + (("2026-06-30",) if max_period_end == "2026-06-30" else ())
    release_status_line = f'release_status = "{release_status}"\n' if release_status else ""
    full_disclosure_line = (
        f"full_disclosure_period_ends = [{_toml_dates(full_disclosure_period_ends)}]\n"
        if full_disclosure_period_ends is not None
        else ""
    )
    supplemental_source_lines = (
        'supplemental_snapshot = "../snapshot.parquet"\n'
        'supplemental_coverage = "../coverage.parquet"\n'
        'company_tracking_dir = "../company_tracking"'
        if max_period_end == "2026-06-30"
        else ""
    )
    path = config_dir / "release.toml"
    path.write_text(
        f"""
[project]
name = "fund_holdings"
schema_version = "2.1.0"

[release]
comparison_baseline = "2022-12-31"
published_period_start = "2023-03-31"
max_period_end = "{max_period_end}"
max_period_label = "{max_period_label}"
{release_status_line}published_period_ends = [{_toml_dates(published)}]
{full_disclosure_line}
[source]
legacy_snapshot_table = "research.fund_holding_snapshot_ready"
legacy_read_only = true
{supplemental_source_lines}

[paths]
legacy_db = "../legacy.duckdb"
market_cache = "../market"
output_dir = "../data"
output_db = "../data/holdings.duckdb"
report_dir = "../data/reports"
export_dir = "../data/exports"
web_dist_path = "../data/web-dist"
web_dist_fallback_path = "../web/dist"
runtime_dir = "../data/runtime"
run_lock = "../data/runtime/fund_holdings.lock"
jobs_dir = "../data/runtime/jobs"

[runtime]
heartbeat_seconds = 15

[server]
host = "127.0.0.1"
port = 8765
""".lstrip(),
        encoding="utf-8",
    )
    return path


def _sql_varchar(value: str | None) -> str:
    return "NULL::VARCHAR" if value is None else f"{builder.sql_literal(value)}::VARCHAR"


def _snapshot_query(
    *,
    period: str,
    source_row_number_type: str = "BIGINT",
    fund_share_code: str = "000001.OF",
    stock_code: str = "600001.SH",
    stock_name: str | None = "Legacy Stock",
    industry_l1_name: str | None = "Legacy L1",
    industry_l2_name: str | None = "Legacy L2",
    industry_l3_name: str | None = "Legacy L3",
    industry_source: str | None = "legacy_industry",
    concept_tags: str | None = "Legacy Concept",
    concept_source: str | None = "legacy_concept",
    fund_name: str | None = "Legacy Fund A",
    fund_company: str | None = "Legacy Manager",
    fund_type: str | None = "Equity",
) -> str:
    return f"""
        SELECT
            {_sql_varchar(fund_share_code)} AS fund_share_code,
            {_sql_varchar(stock_code)} AS stock_code,
            {_sql_varchar(stock_name)} AS stock_name,
            DATE '{period}' AS report_period_end,
            DATE '{period}' AS announcement_date,
            {_sql_varchar(industry_l1_name)} AS industry_l1_name,
            {_sql_varchar(industry_l2_name)} AS industry_l2_name,
            {_sql_varchar(industry_l3_name)} AS industry_l3_name,
            {_sql_varchar(industry_source)} AS industry_source,
            {_sql_varchar(concept_tags)} AS concept_tags,
            {_sql_varchar(concept_source)} AS concept_source,
            {_sql_varchar(fund_name)} AS fund_name,
            {_sql_varchar(fund_company)} AS fund_company,
            {_sql_varchar(fund_type)} AS fund_type,
            'official'::VARCHAR AS source_rank,
            1::{source_row_number_type} AS source_row_number,
            100.0::DOUBLE AS shares,
            1000.0::DOUBLE AS market_value
    """


def _write_snapshot_parquet(path: Path, *, period: str, source_row_number_type: str = "BIGINT") -> None:
    _write_snapshot_queries(
        path,
        [_snapshot_query(period=period, source_row_number_type=source_row_number_type)],
    )


def _write_snapshot_queries(path: Path, queries: list[str]) -> None:
    with duckdb.connect() as conn:
        conn.execute(
            f"COPY ({' UNION ALL '.join(queries)}) TO {builder.sql_literal(path)} (FORMAT PARQUET)"
        )


def _write_legacy_snapshot(path: Path) -> None:
    with duckdb.connect(str(path)) as conn:
        conn.execute("CREATE SCHEMA research")
        conn.execute(
            "CREATE TABLE research.fund_holding_snapshot_ready AS "
            + _snapshot_query(period="2026-03-31")
            + " UNION ALL "
            + _snapshot_query(period="2026-09-30")
        )


def _create_transition_facts(conn: duckdb.DuckDBPyConnection) -> None:
    builder._create_schemas(conn)
    conn.execute(
        """
        CREATE TABLE core.fact_product_stock_disclosure (
            product_id VARCHAR, product_name VARCHAR, representative_share_code VARCHAR,
            representative_share_name VARCHAR, stock_code VARCHAR, stock_name VARCHAR,
            industry_l2_name VARCHAR, concept_tags VARCHAR, report_period_end DATE,
            shares DOUBLE, market_value DOUBLE, aggregate_announcement_date DATE,
            price_trade_date DATE, raw_close DOUBLE, qfq_close DOUBLE, qfq_anchor_date DATE,
            circulating_share_denominator DOUBLE, circulating_market_value DOUBLE,
            price_source VARCHAR, price_null_reason VARCHAR
        )
        """
    )
    conn.execute(
        """
        INSERT INTO core.fact_product_stock_disclosure VALUES
            ('current', 'Current Fund', 'C.OF', 'Current Fund A', 'CURRENT.SH', 'Current Stock',
             'Industry', 'Concept', DATE '2026-03-31', 100, 1000, DATE '2026-04-20',
             DATE '2026-03-31', 10, 10, DATE '2026-06-30', 10000, 100000, 'test', NULL),
            ('current', 'Current Fund', 'C.OF', 'Current Fund A', 'CURRENT.SH', 'Current Stock',
             'Industry', 'Concept', DATE '2026-06-30', 100, 1000, DATE '2026-07-15',
             DATE '2026-06-30', 10, 10, DATE '2026-06-30', 10000, 100000, 'test', NULL),
            ('confirmed-empty', 'Empty Fund', 'E.OF', 'Empty Fund A', 'EMPTY.SH', 'Empty Stock',
             'Industry', 'Concept', DATE '2026-03-31', 100, 1000, DATE '2026-04-20',
             DATE '2026-03-31', 10, 10, DATE '2026-06-30', 10000, 100000, 'test', NULL),
            ('undisclosed', 'Undisclosed Fund', 'U.OF', 'Undisclosed Fund A', 'UNKNOWN.SH', 'Unknown Stock',
             'Industry', 'Concept', DATE '2026-03-31', 100, 1000, DATE '2026-04-20',
             DATE '2026-03-31', 10, 10, DATE '2026-06-30', 10000, 100000, 'test', NULL)
        """
    )
    conn.execute(
        """
        CREATE TABLE core.fact_share_stock_disclosure (
            fund_share_code VARCHAR, product_id VARCHAR, stock_code VARCHAR,
            report_period_end DATE, share_rank BIGINT, shares DOUBLE, market_value DOUBLE,
            stock_name VARCHAR, industry_l2_name VARCHAR
        )
        """
    )
    conn.execute(
        """
        INSERT INTO core.fact_share_stock_disclosure VALUES
            ('C.OF', 'current', 'CURRENT.SH', DATE '2026-03-31', 1, 100, 1000, 'Current Stock', 'Industry'),
            ('C.OF', 'current', 'CURRENT.SH', DATE '2026-06-30', 1, 100, 1000, 'Current Stock', 'Industry'),
            ('E.OF', 'confirmed-empty', 'EMPTY.SH', DATE '2026-03-31', 1, 100, 1000, 'Empty Stock', 'Industry'),
            ('U.OF', 'undisclosed', 'UNKNOWN.SH', DATE '2026-03-31', 1, 100, 1000, 'Unknown Stock', 'Industry')
        """
    )


def _write_coverage_parquet(path: Path) -> None:
    with duckdb.connect() as conn:
        conn.execute(
            f"""
            COPY (
                SELECT * FROM (VALUES
                    ('E.OF', DATE '2026-06-30', 'DISCLOSED_NO_A_SHARE_ROWS', 1::BIGINT, 0::BIGINT, TRUE, TRUE),
                    ('U.OF', DATE '2026-06-30', 'NOT_AVAILABLE', 0::BIGINT, 0::BIGINT, FALSE, FALSE)
                ) AS coverage(
                    fund_share_code, report_period_end, coverage_status, row_count,
                    a_share_row_count, disclosure_confirmed, is_confirmed_disclosure
                )
            ) TO {builder.sql_literal(path)} (FORMAT PARQUET)
            """
        )


def _write_company_tracking_parquet(root: Path) -> None:
    normalized_dir = root / "normalized" / "20260630"
    normalized_dir.mkdir(parents=True)
    path = normalized_dir / "top10_holders.parquet"
    with duckdb.connect() as conn:
        conn.execute(
            f"""
            COPY (
                SELECT
                    '600001.SH'::VARCHAR AS ts_code,
                    '20260715'::VARCHAR AS ann_date,
                    '20260630'::VARCHAR AS end_date,
                    'Evidence Holder'::VARCHAR AS holder_name,
                    'Evidence Holder'::VARCHAR AS holder_name_normalized,
                    1000.0::DOUBLE AS hold_amount,
                    10.0::DOUBLE AS hold_ratio,
                    8.0::DOUBLE AS hold_float_ratio,
                    50.0::DOUBLE AS hold_change,
                    'fund'::VARCHAR AS holder_type,
                    'top10_holders'::VARCHAR AS source_endpoint,
                    '20260630'::VARCHAR AS query_period,
                    '2026-07-16T00:00:00+00:00'::VARCHAR AS fetched_at_utc
            ) TO {builder.sql_literal(path)} (FORMAT PARQUET)
            """
        )


def test_q1_config_defaults_remain_valid_and_q2_is_provisional(tmp_path: Path) -> None:
    q1_path = _write_release_config(
        tmp_path,
        max_period_end="2026-03-31",
        max_period_label="2026Q1",
        release_status=None,
        full_disclosure_period_ends=None,
    )
    q1 = config.load_config(q1_path)
    assert q1.release_status == "INTERIM_COMPLETE"
    assert q1.supplemental_snapshot is None
    assert q1.supplemental_coverage is None
    assert q1.company_tracking_dir is None
    assert tuple(period.isoformat() for period in q1.full_disclosure_period_ends) == FULL_DISCLOSURE_PERIODS

    q2_path = _write_release_config(
        tmp_path / "q2",
        max_period_end="2026-06-30",
        max_period_label="2026Q2",
        release_status="FETCHED_PARTIAL",
        full_disclosure_period_ends=FULL_DISCLOSURE_PERIODS,
    )
    q2 = config.load_config(q2_path)
    assert q2.max_period_end == date(2026, 6, 30)
    assert q2.company_tracking_dir == (tmp_path / "q2" / "company_tracking").resolve()
    assert normalization.standard_periods_for(q2)[-1] == "2026-06-30"
    assert "2026-06-30" not in normalization.full_disclosure_periods_for(q2)

    q2_config = Path(__file__).parents[2] / "config" / "q2-provisional.example.toml"
    with q2_config.open("rb") as handle:
        raw = tomllib.load(handle)
    assert raw["release"]["max_period_end"] == "2026-06-30"
    assert raw["release"]["release_status"] == "QUARTERLY_COMPLETE"
    assert raw["paths"]["output_db"].endswith("holdings_q2_provisional.duckdb")
    assert raw["source"]["supplemental_snapshot"] == (
        "./data/q2_20260630/fund_holding_snapshot_supplemental.parquet"
    )
    assert raw["source"]["supplemental_coverage"] == (
        "./data/q2_20260630/fund_disclosure_coverage.parquet"
    )
    assert raw["source"]["company_tracking_dir"] == "./data/q2_20260630/company_tracking"
    assert (q2_config.parent / raw["source"]["supplemental_snapshot"]).resolve() == (
        q2_config.parent / "data" / "q2_20260630" / "fund_holding_snapshot_supplemental.parquet"
    ).resolve()
    assert raw["paths"]["market_cache"].endswith("market_cache")
    assert raw["paths"]["runtime_dir"] == "./data/runtime_q2"
    assert raw["paths"]["run_lock"] == "./data/runtime_q2/fund_holdings.lock"
    assert raw["paths"]["jobs_dir"] == "./data/runtime_q2/jobs"
    assert (q2_config.parent / raw["paths"]["runtime_dir"]).resolve() != (
        q2_config.parent / "data" / "runtime"
    ).resolve()


def test_q2_source_union_is_read_only_schema_checked_and_uses_configured_cap(tmp_path: Path) -> None:
    legacy_path = tmp_path / "legacy.duckdb"
    supplemental_path = tmp_path / "supplemental.parquet"
    _write_legacy_snapshot(legacy_path)
    _write_snapshot_parquet(supplemental_path, period="2026-06-30")

    with duckdb.connect() as conn:
        conn.execute(f"ATTACH {builder.sql_literal(legacy_path)} AS legacy (READ_ONLY)")
        builder._create_schemas(conn)
        builder._create_metadata_tables(
            conn,
            run_id="test-q2",
            started_at="2026-07-16T00:00:00Z",
            legacy_path=legacy_path,
            market_path=tmp_path,
            market_cache_mode="test",
            market_source_name="test.market",
            target_path=tmp_path / "holdings_q2_provisional.duckdb",
            release_status="FETCHED_PARTIAL",
            max_period_end="2026-06-30",
            supplemental_snapshot=supplemental_path,
            supplemental_coverage=tmp_path / "coverage.parquet",
        )
        builder._create_scoped_snapshot(
            conn,
            run_id="test-q2",
            standard_periods=("2026-03-31", "2026-06-30"),
            max_period_label="2026Q2",
            supplemental_snapshot=supplemental_path,
        )
        periods = conn.execute(
            "SELECT cast(report_period_end AS VARCHAR) FROM staging.scoped_snapshot ORDER BY report_period_end"
        ).fetchall()
        assert periods == [("2026-03-31",), ("2026-06-30",)]
        assert conn.execute(
            "SELECT count(*) FROM audit.snapshot_duplicate_conflict "
            "WHERE audit_reason = 'excluded_after_2026q2'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT release_status, max_period_end, supplemental_snapshot_path "
            "FROM meta.run_manifest"
        ).fetchone() == ("FETCHED_PARTIAL", date(2026, 6, 30), supplemental_path.as_posix())
        assert conn.execute(
            "SELECT source_name FROM meta.legacy_source_metadata "
            "WHERE usage = 'supplemental_snapshot_source'"
        ).fetchone() == (supplemental_path.as_posix(),)


def test_q2_source_union_rejects_a_supplemental_schema_mismatch(tmp_path: Path) -> None:
    legacy_path = tmp_path / "legacy.duckdb"
    supplemental_path = tmp_path / "supplemental.parquet"
    _write_legacy_snapshot(legacy_path)
    _write_snapshot_parquet(
        supplemental_path,
        period="2026-06-30",
        source_row_number_type="VARCHAR",
    )

    with duckdb.connect() as conn:
        conn.execute(f"ATTACH {builder.sql_literal(legacy_path)} AS legacy (READ_ONLY)")
        builder._create_schemas(conn)
        with pytest.raises(ValueError, match="schema must exactly match"):
            builder._create_scoped_snapshot(
                conn,
                run_id="test-q2",
                standard_periods=("2026-03-31", "2026-06-30"),
                max_period_label="2026Q2",
                supplemental_snapshot=supplemental_path,
            )


def test_q2_supplemental_rows_apply_field_specific_reference_precedence(tmp_path: Path) -> None:
    legacy_path = tmp_path / "legacy.duckdb"
    supplemental_path = tmp_path / "supplemental.parquet"
    with duckdb.connect(str(legacy_path)) as conn:
        conn.execute("CREATE SCHEMA research")
        conn.execute(
            "CREATE TABLE research.fund_holding_snapshot_ready AS "
            + _snapshot_query(period="2026-03-31")
            + " UNION ALL "
            + _snapshot_query(
                period="2026-09-30",
                stock_name="Future Stock",
                industry_l1_name="Future L1",
                fund_name="Future Fund A",
            )
        )
    _write_snapshot_queries(
        supplemental_path,
        [
            _snapshot_query(
                period="2026-06-30",
                stock_name=None,
                industry_l1_name=None,
                industry_l2_name="Current L2",
                industry_l3_name=None,
                industry_source=None,
                concept_tags=None,
                concept_source=None,
                fund_name="Current Renamed Fund A",
                fund_company="Current Manager Company Limited",
                fund_type="Current Equity",
            ),
            _snapshot_query(
                period="2026-06-30",
                fund_share_code="NEW.OF",
                stock_code="NEW.SH",
                stock_name=None,
                industry_l1_name=None,
                industry_l2_name=None,
                industry_l3_name=None,
                industry_source=None,
                concept_tags=None,
                concept_source=None,
                fund_name=None,
                fund_company=None,
                fund_type=None,
            ),
        ],
    )

    with duckdb.connect() as conn:
        conn.execute(f"ATTACH {builder.sql_literal(legacy_path)} AS legacy (READ_ONLY)")
        builder._create_schemas(conn)
        builder._create_scoped_snapshot(
            conn,
            run_id="metadata-q2",
            standard_periods=("2026-03-31", "2026-06-30"),
            max_period_label="2026Q2",
            supplemental_snapshot=supplemental_path,
        )
        historical = conn.execute(
            """
            SELECT stock_name, industry_l1_name, industry_l2_name, fund_name, fund_company, fund_type
            FROM staging.source_snapshot
            WHERE report_period_end = DATE '2026-03-31'
            """
        ).fetchone()
        inherited = conn.execute(
            """
            SELECT stock_name, industry_l1_name, industry_l2_name, industry_l3_name,
                   industry_source, concept_tags, concept_source, fund_name, fund_company, fund_type
            FROM staging.supplemental_snapshot
            WHERE stock_code = '600001.SH'
            """
        ).fetchone()
        new_stock = conn.execute(
            """
            SELECT stock_name, industry_l1_name, industry_l2_name, concept_tags, fund_name, fund_company, fund_type
            FROM staging.supplemental_snapshot
            WHERE stock_code = 'NEW.SH'
            """
        ).fetchone()
        raw_current_values = conn.execute(
            "SELECT stock_name, fund_name, fund_company, fund_type "
            "FROM staging.supplemental_snapshot_raw WHERE stock_code = '600001.SH'"
        ).fetchone()

    assert historical == (
        "Legacy Stock",
        "Legacy L1",
        "Legacy L2",
        "Legacy Fund A",
        "Legacy Manager",
        "Equity",
    )
    assert inherited == (
        "Legacy Stock",
        "Legacy L1",
        "Current L2",
        "Legacy L3",
        "legacy_industry",
        "Legacy Concept",
        "legacy_concept",
        "Legacy Fund A",
        "Legacy Manager",
        "Current Equity",
    )
    assert new_stock == (None, None, None, None, None, None, None)
    assert raw_current_values == (
        None,
        "Current Renamed Fund A",
        "Current Manager Company Limited",
        "Current Equity",
    )


def test_supplemental_reconciliation_uses_published_fact_grain() -> None:
    with duckdb.connect() as conn:
        builder._create_schemas(conn)
        conn.execute(
            """
            CREATE TABLE staging.supplemental_snapshot_raw (
                fund_share_code VARCHAR,
                stock_code VARCHAR,
                report_period_end DATE,
                announcement_date DATE
            );
            INSERT INTO staging.supplemental_snapshot_raw VALUES
                ('A.OF', '600001.SH', DATE '2026-06-30', DATE '2026-07-20'),
                ('A.OF', '600001.SH', DATE '2026-06-30', DATE '2026-07-21'),
                ('B.OF', '000001.SZ', DATE '2026-06-30', DATE '2026-07-21');

            CREATE TABLE core.fact_share_stock_disclosure (
                fund_share_code VARCHAR,
                stock_code VARCHAR,
                report_period_end DATE
            );
            INSERT INTO core.fact_share_stock_disclosure VALUES
                ('A.OF', '600001.SH', DATE '2026-06-30'),
                ('B.OF', '000001.SZ', DATE '2026-06-30');
            """
        )

        builder._create_supplemental_source_reconciliation(conn)
        reconciliation = conn.execute(
            """
            SELECT source_row_count, fact_row_count
            FROM staging.supplemental_source_reconciliation
            WHERE report_period_end = DATE '2026-06-30'
            """
        ).fetchone()

    assert reconciliation == (2, 2)


def test_q2_transitions_require_explicit_product_and_share_disclosure(tmp_path: Path) -> None:
    coverage_path = tmp_path / "coverage.parquet"
    _write_coverage_parquet(coverage_path)
    with duckdb.connect() as conn:
        _create_transition_facts(conn)
        builder._create_disclosure_coverage(
            conn,
            supplemental_coverage=coverage_path,
            max_period_end="2026-06-30",
        )
        builder._create_top10_transitions(
            conn,
            run_id="coverage-q2",
            tolerance=1e-9,
            standard_periods=("2026-03-31", "2026-06-30"),
            provisional_period="2026-06-30",
        )
        product_transitions = conn.execute(
            """
            SELECT product_id, action
            FROM mart.fact_top10_transition
            WHERE report_period_end = DATE '2026-06-30'
            ORDER BY product_id
            """
        ).fetchall()
        share_transitions = conn.execute(
            """
            SELECT fund_share_code, action
            FROM staging.share_top10_transition
            WHERE report_period_end = DATE '2026-06-30'
            ORDER BY fund_share_code
            """
        ).fetchall()
        product_coverage = conn.execute(
            """
            SELECT product_id, confirmed_current_disclosure, is_empty_result
            FROM staging.fund_disclosure_coverage
            ORDER BY product_id
            """
        ).fetchall()
        raw_codes = conn.execute(
            "SELECT fund_share_code FROM staging.fund_disclosure_coverage_raw ORDER BY fund_share_code"
        ).fetchall()

    assert product_transitions == [("confirmed-empty", "exited_top10"), ("current", "flat")]
    assert share_transitions == [("C.OF", "flat"), ("E.OF", "exited_top10")]
    assert product_coverage == [
        ("confirmed-empty", True, False),
        ("current", True, False),
        ("undisclosed", False, True),
    ]
    assert raw_codes == [("E.OF",), ("U.OF",)]


def test_q2_company_evidence_is_isolated_from_holdings_and_actions(tmp_path: Path) -> None:
    company_tracking_dir = tmp_path / "company_tracking"
    _write_company_tracking_parquet(company_tracking_dir)

    with duckdb.connect() as conn:
        _create_transition_facts(conn)
        builder._create_top10_transitions(
            conn,
            run_id="company-evidence-q2",
            tolerance=1e-9,
            standard_periods=("2026-03-31", "2026-06-30"),
        )
        facts_before = conn.execute(
            "SELECT * FROM core.fact_product_stock_disclosure "
            "ORDER BY product_id, stock_code, report_period_end"
        ).fetchall()
        product_actions_before = conn.execute(
            "SELECT * FROM mart.fact_top10_transition "
            "ORDER BY product_id, stock_code, report_period_end"
        ).fetchall()
        share_actions_before = conn.execute(
            "SELECT * FROM staging.share_top10_transition "
            "ORDER BY fund_share_code, stock_code, report_period_end"
        ).fetchall()

        builder._create_company_evidence(
            conn,
            company_tracking_dir=company_tracking_dir,
            report_period="2026-06-30",
            run_id="company-evidence-q2",
        )

        facts_after = conn.execute(
            "SELECT * FROM core.fact_product_stock_disclosure "
            "ORDER BY product_id, stock_code, report_period_end"
        ).fetchall()
        product_actions_after = conn.execute(
            "SELECT * FROM mart.fact_top10_transition "
            "ORDER BY product_id, stock_code, report_period_end"
        ).fetchall()
        share_actions_after = conn.execute(
            "SELECT * FROM staging.share_top10_transition "
            "ORDER BY fund_share_code, stock_code, report_period_end"
        ).fetchall()
        evidence_row = conn.execute(
            "SELECT run_id, schema_version, ts_code, holder_name "
            "FROM reference.company_top10_holders"
        ).fetchone()
        empty_counts = conn.execute(
            """
            SELECT
                (SELECT count(*) FROM reference.company_top10_floatholders),
                (SELECT count(*) FROM reference.company_holdernumber),
                (SELECT count(*) FROM reference.company_holdertrade)
            """
        ).fetchone()
        empty_columns = conn.execute(
            "DESCRIBE reference.company_holdertrade"
        ).fetchall()

    assert facts_after == facts_before
    assert product_actions_after == product_actions_before
    assert share_actions_after == share_actions_before
    assert evidence_row == (
        "company-evidence-q2",
        builder.SCHEMA_VERSION,
        "600001.SH",
        "Evidence Holder",
    )
    assert empty_counts == (0, 0, 0)
    assert [(row[0], row[1]) for row in empty_columns[:2]] == [
        ("run_id", "VARCHAR"),
        ("schema_version", "VARCHAR"),
    ]


def test_q2_failed_read_only_audit_prevents_atomic_publication(tmp_path: Path, monkeypatch) -> None:
    q2_path = _write_release_config(
        tmp_path,
        max_period_end="2026-06-30",
        max_period_label="2026Q2",
        release_status="FETCHED_PARTIAL",
        full_disclosure_period_ends=FULL_DISCLOSURE_PERIODS,
    )
    q2 = config.load_config(q2_path)
    temp_path = tmp_path / "holdings.tmp.duckdb"
    target_path = tmp_path / "holdings_q2_provisional.duckdb"
    temp_path.write_bytes(b"temporary warehouse")
    audit_calls: list[tuple[bool, config.Config]] = []
    replace_calls: list[tuple[Path, Path]] = []

    def fake_run_audit(audit_config: config.Config, *, hard: bool) -> dict:
        audit_calls.append((hard, audit_config))
        failed = not hard
        return {
            "status": "FAILED" if failed else "PASSED",
            "hard": hard,
            "file_sha256": "same-hash",
            "checks": [
                {
                    "name": "dynamic_q2_gate",
                    "passed": not failed,
                    "observed": "failed" if failed else "passed",
                    "detail": "",
                }
            ],
        }

    monkeypatch.setattr(builder, "run_audit", fake_run_audit)
    monkeypatch.setattr(builder_publish, "run_audit", fake_run_audit)
    monkeypatch.setattr(builder.os, "replace", lambda source, target: replace_calls.append((source, target)))

    with pytest.raises(RuntimeError, match="read-only normal or hard audit failed"):
        builder._publish_after_audits(q2, temp_path, target_path)

    assert [hard for hard, _ in audit_calls] == [False, True]
    assert replace_calls == []
    assert all(isinstance(audit_config, config.Config) for _, audit_config in audit_calls)
    assert all(audit_config.output_db == temp_path for _, audit_config in audit_calls)
    assert all(audit_config.release_status == "FETCHED_PARTIAL" for _, audit_config in audit_calls)
    assert all(audit_config.supplemental_coverage == (tmp_path / "coverage.parquet") for _, audit_config in audit_calls)
