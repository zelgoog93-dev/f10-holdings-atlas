from __future__ import annotations

import csv
from datetime import date
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import duckdb
from fastapi.testclient import TestClient

from fund_holdings.api import create_app
from fund_holdings.queries import (
    FUND_REVERSE_LOOKUP_COLUMNS,
    STOCK_QUADRANT_COLUMNS,
    STOCK_TIMELINE_COLUMNS,
    get_meta,
    get_stock,
)


def _column_type(name: str) -> str:
    if name in {"watch_pool_eligible", "price_is_derived"}:
        return "BOOLEAN"
    if name.endswith("_date") or name.endswith("_period_end") or name == "report_period_end":
        return "DATE"
    if name.endswith("_count") or name in {"x_product", "y_product", "x_share", "y_share"}:
        return "BIGINT"
    if any(
        token in name
        for token in (
            "shares",
            "market_value",
            "capital_flow",
            "close",
            "ratio",
            "pct",
            "price",
            "amount",
        )
    ):
        return "DOUBLE"
    return "VARCHAR"


def _create_relation(conn: duckdb.DuckDBPyConnection, relation: str, columns: tuple[str, ...]) -> None:
    unique_columns = tuple(dict.fromkeys(columns))
    definitions = ", ".join(f'"{name}" {_column_type(name)}' for name in unique_columns)
    conn.execute(f"CREATE TABLE {relation} ({definitions})")


def _insert(conn: duckdb.DuckDBPyConnection, relation: str, values: dict[str, object]) -> None:
    columns = ", ".join(f'"{name}"' for name in values)
    placeholders = ", ".join("?" for _ in values)
    conn.execute(f"INSERT INTO {relation} ({columns}) VALUES ({placeholders})", list(values.values()))


def _build_database(path: Path, *, provisional: bool) -> None:
    period = date(2026, 6, 30) if provisional else date(2026, 3, 31)
    with duckdb.connect(str(path)) as conn:
        for schema in ("meta", "presentation", "mart", "audit", "staging"):
            conn.execute(f"CREATE SCHEMA {schema}")
        if provisional:
            conn.execute("CREATE SCHEMA reference")
        conn.execute("CREATE TABLE meta.schema_version AS SELECT '2.0.0'::VARCHAR AS schema_version")
        if provisional:
            conn.execute(
                """
                CREATE TABLE meta.run_manifest AS
                SELECT 'q2-run'::VARCHAR AS run_id, 'PASSED'::VARCHAR AS status,
                       '2.0.0'::VARCHAR AS schema_version, 'FETCHED_PARTIAL'::VARCHAR AS release_status,
                       DATE '2026-06-30' AS max_period_end,
                       '2026-07-16T06:30:00Z'::VARCHAR AS completed_at
                """
            )
            run_id = "q2-run"
        else:
            conn.execute(
                """
                CREATE TABLE meta.run_manifest AS
                SELECT 'q1-run'::VARCHAR AS run_id, 'PASSED'::VARCHAR AS status,
                       '2.0.0'::VARCHAR AS schema_version,
                       '2026-07-15T00:00:00Z'::VARCHAR AS completed_at
                """
            )
            run_id = "q1-run"

        _create_relation(conn, "presentation.stock_quadrant", STOCK_QUADRANT_COLUMNS)
        _create_relation(conn, "presentation.stock_timeline", STOCK_TIMELINE_COLUMNS)
        stock_values = {
            "run_id": run_id,
            "schema_version": "2.0.0",
            "report_period_end": period,
            "stock_code": "600001.SH",
            "stock_name": "示例证券",
            "industry_l2_name": "软件开发",
            "concept_tags": "人工智能",
            "quality_grade": "A",
            "holder_product_count": 2,
            "add_product_count": 1,
            "reduce_product_count": 0,
            "entered_top10_product_count": 1,
            "exited_top10_product_count": 1,
            "x_product": 1,
            "y_product": 0,
            "continuous_top10_product_count": 1,
            "observable_flow_product_count": 1,
            "net_observed_capital_flow_qfq": 1_000_000.0,
            "holder_share_count": 2,
            "add_share_count": 1,
            "reduce_share_count": 0,
            "entered_top10_share_count": 1,
            "exited_top10_share_count": 1,
            "x_share": 1,
            "y_share": 0,
            "watch_pool_eligible": True,
        }
        _insert(conn, "presentation.stock_quadrant", stock_values)
        _insert(conn, "presentation.stock_timeline", stock_values)

        _create_relation(conn, "mart.fund_stock_reverse_lookup", FUND_REVERSE_LOOKUP_COLUMNS)
        _insert(
            conn,
            "mart.fund_stock_reverse_lookup",
            {
                "run_id": run_id,
                "schema_version": "2.0.0",
                "report_period_end": period,
                "product_id": "product-1",
                "product_name": "示例基金",
                "representative_share_code": "000001.OF",
                "representative_share_name": "示例基金A",
                "stock_code": "600001.SH",
                "stock_name": "示例证券",
                "industry_l2_name": "软件开发",
                "top10_action": "exited_top10" if provisional else "add",
                "previous_shares": 100.0,
                "current_shares": 0.0 if provisional else 120.0,
                "previous_market_value": 1000.0,
                "current_market_value": 0.0 if provisional else 1200.0,
                "quality_grade": "A",
            },
        )
        conn.execute(
            "CREATE TABLE staging.share_enriched (fund_share_code VARCHAR, product_id VARCHAR, report_period_end DATE)"
        )
        conn.executemany(
            "INSERT INTO staging.share_enriched VALUES (?, ?, ?)",
            [("000001.OF", "product-1", period), ("000002.OF", "product-1", period)],
        )

        if not provisional:
            return

        conn.execute(
            """
            CREATE TABLE audit.fund_disclosure_coverage (
                fund_share_code VARCHAR, product_id VARCHAR, report_period_end DATE,
                coverage_status VARCHAR, disclosure_confirmed BOOLEAN,
                a_share_row_count BIGINT, request_state VARCHAR, error_category VARCHAR,
                coverage_as_of VARCHAR
            )
            """
        )
        conn.executemany(
            "INSERT INTO audit.fund_disclosure_coverage VALUES (?, ?, DATE '2026-06-30', ?, ?, ?, ?, ?, ?)",
            [
                ("000001.OF", "product-1", "DISCLOSED_WITH_A_SHARE_ROWS", True, 10, "FETCHED", None, "2026-07-16T06:00:00Z"),
                ("000002.OF", "product-1", "DISCLOSED_NO_A_SHARE_ROWS", True, 0, "FETCHED", None, "2026-07-16T06:05:00Z"),
                ("000003.OF", "product-2", "NOT_AVAILABLE", False, 0, "NOT_REQUESTED", None, "2026-07-16T06:10:00Z"),
                ("000004.OF", "product-3", "CALL_FAILED", False, 0, "FETCH_FAILED", "timeout", "2026-07-16T06:15:00Z"),
            ],
        )
        conn.execute(
            """
            CREATE TABLE reference.company_top10_holders (
                ts_code VARCHAR, ann_date VARCHAR, end_date VARCHAR, holder_name VARCHAR,
                hold_amount DOUBLE, hold_ratio DOUBLE, hold_float_ratio DOUBLE,
                hold_change DOUBLE, holder_type VARCHAR, fetched_at_utc VARCHAR
            )
            """
        )
        conn.execute(
            "INSERT INTO reference.company_top10_holders VALUES ('600001.SH','20260715','20260630','股东甲',1000,5.5,6.1,100,'机构','2026-07-16T06:20:00Z')"
        )
        conn.execute("CREATE TABLE reference.company_top10_floatholders AS SELECT * FROM reference.company_top10_holders")
        conn.execute(
            """
            CREATE TABLE reference.company_holdernumber (
                ts_code VARCHAR, ann_date VARCHAR, end_date VARCHAR, holder_num BIGINT,
                query_period VARCHAR, fetched_at_utc VARCHAR
            )
            """
        )
        conn.executemany(
            "INSERT INTO reference.company_holdernumber VALUES (?, ?, ?, ?, ?, '2026-07-16T06:20:00Z')",
            [
                ("600001.SH", "20260715", "20260630", 900, "20260630"),
                ("600001.SH", "20260415", "20260331", 1000, "20260331"),
            ],
        )
        conn.execute(
            """
            CREATE TABLE reference.company_holdertrade (
                ts_code VARCHAR, ann_date VARCHAR, holder_name VARCHAR, holder_type VARCHAR,
                in_de VARCHAR, change_vol DOUBLE, change_ratio DOUBLE, after_share DOUBLE,
                after_ratio DOUBLE, avg_price DOUBLE, begin_date VARCHAR, close_date VARCHAR,
                query_period VARCHAR, fetched_at_utc VARCHAR
            )
            """
        )
        conn.execute(
            "INSERT INTO reference.company_holdertrade VALUES ('600001.SH','20260710','股东乙','高管','DE',50,0.2,950,3.8,20,'20260701','20260708','20260630','2026-07-16T06:25:00Z')"
        )


def _config(path: Path, *, provisional: bool) -> SimpleNamespace:
    return SimpleNamespace(
        output_db=path,
        schema_version="2.0.0",
        published_period_ends=(date(2026, 6, 30),) if provisional else (date(2026, 3, 31),),
        bind_host="127.0.0.1",
        api_max_page_size=500,
        api_export_max_rows=100,
    )


def test_q2_meta_exposes_release_and_distinct_share_coverage(tmp_path: Path) -> None:
    db_path = tmp_path / "q2.duckdb"
    _build_database(db_path, provisional=True)

    meta = get_meta(_config(db_path, provisional=True))

    assert meta["release_status"] == "FETCHED_PARTIAL"
    assert meta["max_period_end"] == "2026-06-30"
    assert meta["is_provisional"] is True
    assert meta["coverage_as_of"] == "2026-07-16T06:15:00Z"
    assert meta["share_universe_count"] == 4
    assert meta["product_universe_count"] == 3
    assert meta["source_count"] == 2
    assert (meta["confirmed_count"], meta["confirmed_ratio"]) == (2, 0.5)
    assert (meta["disclosed_with_a_share_count"], meta["disclosed_with_a_share_ratio"]) == (1, 0.25)
    assert (meta["not_available_count"], meta["not_available_ratio"]) == (1, 0.25)
    assert (meta["failed_count"], meta["failed_ratio"]) == (1, 0.25)
    assert meta["exit_interpretation_enabled"] is False
    assert meta["acquisition_complete"] is False
    assert meta["coverage_complete"] is False
    assert meta["unrequested_count"] == 1
    assert meta["empty_unconfirmed_count"] == 0


def test_q2_meta_prefers_share_level_raw_coverage_over_product_rollup(tmp_path: Path) -> None:
    db_path = tmp_path / "q2-raw-coverage.duckdb"
    _build_database(db_path, provisional=True)
    with duckdb.connect(str(db_path)) as conn:
        conn.execute("DROP TABLE audit.fund_disclosure_coverage")
        conn.execute(
            """
            CREATE TABLE staging.fund_disclosure_coverage_raw (
                fund_share_code VARCHAR, report_period_end DATE, coverage_status VARCHAR,
                a_share_row_count BIGINT, request_state VARCHAR, error_category VARCHAR,
                fetched_at_utc VARCHAR
            )
            """
        )
        conn.executemany(
            "INSERT INTO staging.fund_disclosure_coverage_raw VALUES (?, DATE '2026-06-30', ?, ?, ?, ?, ?)",
            [
                ("000001.OF", "DISCLOSED_WITH_A_SHARE_ROWS", 10, "FETCHED", None, "2026-07-16T06:00:00Z"),
                ("000002.OF", "DISCLOSED_NO_A_SHARE_ROWS", 0, "FETCHED", None, "2026-07-16T06:01:00Z"),
                ("000003.OF", "NOT_AVAILABLE", 0, "NOT_REQUESTED", None, "2026-07-16T06:02:00Z"),
            ],
        )
        conn.execute(
            """
            CREATE TABLE staging.fund_disclosure_coverage (
                product_id VARCHAR, report_period_end DATE, disclosure_status VARCHAR,
                confirmed_current_disclosure BOOLEAN
            )
            """
        )
        conn.execute(
            "INSERT INTO staging.fund_disclosure_coverage VALUES ('product-1', DATE '2026-06-30', 'DISCLOSED_WITH_A_SHARE_ROWS', TRUE)"
        )

    meta = get_meta(_config(db_path, provisional=True))

    assert meta["share_universe_count"] == 3
    assert meta["confirmed_count"] == 2
    assert meta["confirmed_ratio"] == 0.666667
    assert meta["coverage_relation"] == "staging.fund_disclosure_coverage_raw"


def test_native_coverage_timestamp_retains_utc_contract(tmp_path: Path) -> None:
    db_path = tmp_path / "q2-utc.duckdb"
    _build_database(db_path, provisional=True)
    with duckdb.connect(str(db_path)) as conn:
        conn.execute("DROP TABLE audit.fund_disclosure_coverage")
        conn.execute("""
            CREATE TABLE staging.fund_disclosure_coverage_raw AS
            SELECT '000001.OF' AS fund_share_code, DATE '2026-06-30' AS report_period_end,
                   'DISCLOSED_WITH_A_SHARE_ROWS' AS coverage_status,
                   'FETCHED' AS request_state, '2026-09-28 07:01:37' AS coverage_as_of
        """)
    assert get_meta(_config(db_path, provisional=True))["coverage_as_of"] == '2026-09-28T07:01:37Z'


def test_raw_coverage_maps_each_share_to_latest_canonical_product(tmp_path: Path) -> None:
    db_path = tmp_path / "q2-latest-product.duckdb"
    _build_database(db_path, provisional=True)
    with duckdb.connect(str(db_path)) as conn:
        conn.execute("DROP TABLE audit.fund_disclosure_coverage")
        conn.execute(
            """
            CREATE TABLE staging.fund_disclosure_coverage_raw (
                fund_share_code VARCHAR, report_period_end DATE, coverage_status VARCHAR,
                a_share_row_count BIGINT, request_state VARCHAR, error_category VARCHAR,
                fetched_at_utc VARCHAR
            )
            """
        )
        conn.executemany(
            "INSERT INTO staging.fund_disclosure_coverage_raw VALUES (?, DATE '2026-06-30', ?, ?, ?, ?, ?)",
            [
                ("000001.OF", "DISCLOSED_WITH_A_SHARE_ROWS", 10, "FETCHED", None, "2026-07-16T06:00:00Z"),
                ("000002.OF", "NOT_AVAILABLE", 0, "NOT_REQUESTED", None, "2026-07-16T06:01:00Z"),
            ],
        )
        conn.execute(
            "INSERT INTO staging.share_enriched VALUES ('000001.OF', 'retired-product', DATE '2025-12-31')"
        )

    meta = get_meta(_config(db_path, provisional=True))

    assert meta["share_universe_count"] == 2
    assert meta["product_universe_count"] == 1


def test_q1_meta_defaults_to_complete_and_derives_universe_counts(tmp_path: Path) -> None:
    db_path = tmp_path / "q1.duckdb"
    _build_database(db_path, provisional=False)

    meta = get_meta(_config(db_path, provisional=False))

    assert meta["release_status"] == "INTERIM_COMPLETE"
    assert meta["max_period_end"] == "2026-03-31"
    assert meta["is_provisional"] is False
    assert meta["share_universe_count"] == 2
    assert meta["product_universe_count"] == 1
    assert meta["confirmed_ratio"] == 1.0
    assert meta["exit_interpretation_enabled"] is True


def test_stock_detail_reads_reference_company_evidence_and_qoq(tmp_path: Path) -> None:
    db_path = tmp_path / "q2.duckdb"
    _build_database(db_path, provisional=True)

    detail = get_stock(_config(db_path, provisional=True), "600001.SH", period="2026Q2")
    tracking = detail["post_report_tracking"]

    assert tracking["status"] == "available"
    assert tracking["evidence_only"] is True
    assert tracking["top10_holders"]["source_relation"] == "reference.company_top10_holders"
    assert tracking["top10_holders"]["items"][0]["holder_name"] == "股东甲"
    assert tracking["holder_number"]["qoq_change"] == -100.0
    assert tracking["holder_number"]["qoq_ratio"] == -0.1
    assert tracking["holder_trades"]["items"][0]["in_de"] == "DE"


def test_empty_company_holdertrade_is_indeterminate_not_no_trade(tmp_path: Path) -> None:
    db_path = tmp_path / "q2.duckdb"
    _build_database(db_path, provisional=True)
    with duckdb.connect(str(db_path)) as conn:
        conn.execute("DELETE FROM reference.company_holdertrade")

    detail = get_stock(_config(db_path, provisional=True), "600001.SH", period="2026Q2")
    trades = detail["post_report_tracking"]["holder_trades"]

    assert trades["status"] == "indeterminate"
    assert trades["reason"] == "company_holdertrade_no_rows_indeterminate_not_evidence_of_no_trade"
    assert trades["items"] == []


def test_export_api_prepends_release_and_coverage_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "q2.duckdb"
    _build_database(db_path, provisional=True)

    with TestClient(create_app(_config(db_path, provisional=True))) as client:
        response = client.get("/api/v1/export", params={"period": "2026Q2"})

    assert response.status_code == 200
    assert response.headers["x-release-status"] == "FETCHED_PARTIAL"
    rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0]["发布状态"] == "FETCHED_PARTIAL"
    assert rows[0]["是否暂定"] == "true"
    assert rows[0]["已确认源份额数"] == "2"
    assert rows[0]["已确认披露数"] == "2"
    assert rows[0]["已确认披露率"] == "0.5"
