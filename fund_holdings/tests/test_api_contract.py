from __future__ import annotations

import csv
from datetime import date
from io import StringIO
from types import SimpleNamespace

import duckdb
import pytest
from fastapi.testclient import TestClient

from fund_holdings.api import create_app
from fund_holdings.export import write_filtered_export
from fund_holdings.queries import QueryValidationError, get_filter_facets, get_industry, get_meta, get_quadrant, get_quality, get_stock


@pytest.fixture()
def published_config(tmp_path):
    db_path = tmp_path / "published.duckdb"
    with duckdb.connect(str(db_path)) as conn:
        for schema in ("meta", "presentation", "mart"):
            conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute("CREATE TABLE meta.schema_version AS SELECT '2.0.0'::VARCHAR AS schema_version")
        conn.execute(
            """
            CREATE TABLE meta.run_manifest AS
            SELECT 'test-run'::VARCHAR AS run_id, 'PASSED'::VARCHAR AS status,
                   '2.0.0'::VARCHAR AS schema_version, '2026-07-15T00:00:00Z'::VARCHAR AS completed_at
            """
        )
        stock_sql = """
            SELECT 'test-run'::VARCHAR AS run_id, '2.0.0'::VARCHAR AS schema_version,
                   DATE '2026-03-31' AS report_period_end, '600001.SH'::VARCHAR AS stock_code,
                   '示例证券'::VARCHAR AS stock_name, '软件开发'::VARCHAR AS industry_l2_name,
                   '人工智能;算力概念'::VARCHAR AS concept_tags, 'A'::VARCHAR AS quality_grade,
                   8::BIGINT AS holder_product_count, 5::BIGINT AS add_product_count,
                   1::BIGINT AS reduce_product_count, 4::BIGINT AS entered_top10_product_count,
                   1::BIGINT AS exited_top10_product_count, 4::BIGINT AS x_product, 3::BIGINT AS y_product,
                   6::BIGINT AS continuous_top10_product_count,
                   6::BIGINT AS observable_flow_product_count,
                   20000000.0::DOUBLE AS added_observed_shares,
                   5000000.0::DOUBLE AS reduced_observed_shares,
                   30000000.0::DOUBLE AS entered_top10_current_shares,
                   4000000.0::DOUBLE AS exited_top10_previous_shares,
                   15000000.0::DOUBLE AS net_observed_shares_delta,
                   25000000.0::DOUBLE AS gross_observed_shares_delta,
                   250000000.0::DOUBLE AS net_observed_capital_flow_qfq,
                   12::BIGINT AS holder_share_count, 7::BIGINT AS add_share_count,
                   2::BIGINT AS reduce_share_count, 6::BIGINT AS entered_top10_share_count,
                   2::BIGINT AS exited_top10_share_count, 5::BIGINT AS x_share, 4::BIGINT AS y_share,
                   DATE '2026-04-28' AS latest_announcement_date, DATE '2026-04-28' AS price_trade_date,
                   20.0::DOUBLE AS raw_close, 19.5::DOUBLE AS qfq_close,
                   DATE '2026-05-15' AS qfq_anchor_date,
                   1000000000.0::DOUBLE AS circulating_share_denominator,
                   10000000000.0::DOUBLE AS circulating_market_value,
                   50000000.0::DOUBLE AS top10_disclosed_shares,
                   500000000.0::DOUBLE AS top10_disclosed_market_value,
                   0.05::DOUBLE AS top10_disclosed_shares_pct_circulating_shares,
                   0.05::DOUBLE AS top10_disclosed_mv_pct_circ_mv, 'tushare_cache'::VARCHAR AS price_source,
                   NULL::VARCHAR AS price_null_reason,
                   3::BIGINT AS recent_4_positive_period_count, TRUE AS watch_pool_eligible,
                   'quality_grade_ok;x_product_ok;net_observed_capital_flow_qfq_ok;holder_product_count_ok;recent_4_positive_period_count_ok'::VARCHAR AS watch_reason
        """
        conn.execute(f"CREATE TABLE presentation.stock_quadrant AS {stock_sql}")
        conn.execute(f"CREATE TABLE presentation.stock_timeline AS {stock_sql}")
        conn.execute(
            """
            CREATE TABLE presentation.industry_quadrant AS
            SELECT run_id, schema_version, report_period_end, industry_l2_name, quality_grade,
                   0.20::DOUBLE AS constituent_median_report_period_return_pct,
                   0.25::DOUBLE AS disclosed_value_weighted_report_period_return_pct,
                   holder_product_count, add_product_count, reduce_product_count,
                   entered_top10_product_count, exited_top10_product_count, x_product, y_product,
                   continuous_top10_product_count, observable_flow_product_count,
                   net_observed_capital_flow_qfq,
                   holder_share_count, add_share_count, reduce_share_count,
                   entered_top10_share_count, exited_top10_share_count, x_share, y_share,
                   latest_announcement_date, circulating_market_value, top10_disclosed_market_value,
                   top10_disclosed_mv_pct_circ_mv, recent_4_positive_period_count,
                   watch_pool_eligible, watch_reason
            FROM presentation.stock_quadrant
            """
        )
        conn.execute(
            """
            CREATE TABLE mart.fund_stock_reverse_lookup AS
            SELECT 'test-run'::VARCHAR AS run_id, '2.0.0'::VARCHAR AS schema_version,
                   DATE '2026-03-31' AS report_period_end, DATE '2025-12-31' AS previous_report_period_end,
                   'product-1'::VARCHAR AS product_id, '示例基金'::VARCHAR AS product_name,
                   '000001.OF'::VARCHAR AS representative_share_code, '示例基金A'::VARCHAR AS representative_share_name,
                   '600001.SH'::VARCHAR AS stock_code, '示例证券'::VARCHAR AS stock_name,
                   '软件开发'::VARCHAR AS industry_l2_name, 'add'::VARCHAR AS top10_action,
                   100.0::DOUBLE AS previous_shares, 120.0::DOUBLE AS current_shares,
                   1900.0::DOUBLE AS previous_market_value, 2400.0::DOUBLE AS current_market_value,
                   20.0::DOUBLE AS observed_shares_delta,
                   390.0::DOUBLE AS observed_capital_flow_qfq,
                   'A'::VARCHAR AS quality_grade, TRUE AS watch_pool_eligible,
                   'quality_grade_ok'::VARCHAR AS watch_reason
            """
        )
        conn.execute(
            """
            CREATE TABLE presentation.quality_summary AS
            SELECT 'test-run'::VARCHAR AS run_id, '2.0.0'::VARCHAR AS schema_version
            """
        )
    return SimpleNamespace(
        output_db=db_path,
        schema_version="2.0.0",
        published_period_ends=(date(2026, 3, 31),),
        bind_host="127.0.0.1",
        api_max_page_size=500,
        export_dir=tmp_path / "exports",
    )


def test_meta_exposes_dashboard_dimensions(published_config) -> None:
    meta = get_meta(published_config)
    assert meta["status"] == "PASSED"
    assert meta["periods"] == ["2026-03-31"]
    assert meta["industries"] == ["软件开发"]
    assert meta["concepts"] == ["人工智能", "算力概念"]


def test_quadrant_switches_product_and_share_counts(published_config) -> None:
    product = get_quadrant(published_config, count_unit="product")
    share = get_quadrant(published_config, count_unit="share")
    assert product.items[0]["holder_count"] == 8
    assert product.items[0]["x"] == 4
    assert product.items[0]["net_observed_capital_flow_qfq"] == 250_000_000.0
    assert product.items[0]["top10_disclosed_shares_pct_circulating_shares"] == 0.05
    assert share.items[0]["holder_count"] == 12
    assert share.items[0]["x"] == 5


def test_stock_detail_separates_timeline_from_funds(published_config) -> None:
    detail = get_stock(published_config, "600001.sh", count_unit="product")
    assert detail["stock"]["stock_name"] == "示例证券"
    assert detail["timeline"][0]["holder_count"] == 8
    assert detail["timeline"][0]["added_observed_shares"] == 20_000_000.0
    assert detail["timeline"][0]["net_observed_shares_delta"] == 15_000_000.0
    assert detail["funds"][0]["product_id"] == "product-1"
    assert detail["funds"][0]["observed_capital_flow_qfq"] == 390.0


def test_stock_detail_resolves_unique_six_digit_code(published_config) -> None:
    detail = get_stock(published_config, "600001", count_unit="product")
    assert detail["stock"]["stock_code"] == "600001.SH"
    assert detail["stock"]["stock_name"] == "示例证券"


def test_facets_filter_industry_and_concept_bidirectionally(published_config) -> None:
    with duckdb.connect(str(published_config.output_db)) as connection:
        connection.execute(
            """
            INSERT INTO presentation.stock_quadrant
            SELECT * REPLACE (
                '600002.SH' AS stock_code,
                '芯片样例' AS stock_name,
                '半导体' AS industry_l2_name,
                '人工智能;存储芯片' AS concept_tags
            ) FROM presentation.stock_quadrant LIMIT 1
            """
        )
        connection.execute(
            """
            INSERT INTO presentation.stock_quadrant
            SELECT * REPLACE (
                '600003.SH' AS stock_code,
                '消费样例' AS stock_name,
                '白酒' AS industry_l2_name,
                '消费' AS concept_tags
            ) FROM presentation.stock_quadrant LIMIT 1
            """
        )

    by_industry = get_filter_facets(published_config, period="2026Q1", industry="软件开发")
    assert by_industry["concepts"] == ["人工智能", "算力概念"]
    assert by_industry["industries"] == ["半导体", "白酒", "软件开发"]

    by_concept = get_filter_facets(published_config, period="2026Q1", concept="人工智能")
    assert by_concept["industries"] == ["半导体", "软件开发"]
    assert by_concept["concepts"] == ["人工智能", "存储芯片", "消费", "算力概念"]


def test_industry_detail_uses_period_order(published_config) -> None:
    detail = get_industry(published_config, "软件开发", period="2026Q1")
    assert detail["industry"]["industry_name"] == "软件开发"
    assert detail["timeline"][0]["holder_count"] == 8
    assert detail["timeline"][0]["constituent_median_report_period_return_pct"] == 0.20
    assert detail["timeline"][0]["disclosed_value_weighted_report_period_return_pct"] == 0.25


def test_quality_returns_buckets_and_watch_pool(published_config) -> None:
    quality = get_quality(published_config)
    assert quality["summary"] == [{"grade": "A", "count": 1, "eligible_count": 1}]
    assert quality["watch_pool"][0]["stock_code"] == "600001.SH"


def test_invalid_period_is_rejected(published_config) -> None:
    with pytest.raises(QueryValidationError):
        get_quadrant(published_config, period="2026-06-30")


def test_quarter_label_is_accepted(published_config) -> None:
    result = get_quadrant(published_config, period="2026Q1")
    assert result.applied_filters["period"] == "2026-03-31"


def test_cli_export_writer_publishes_utf8_bom_csv_atomically(published_config) -> None:
    result = write_filtered_export(
        published_config,
        period="2026Q1",
        entity="stock",
        count_unit="product",
    )
    csv_path = published_config.export_dir / "基金持仓筛选_stock_2026Q1_product.csv"
    assert result["csv"] == str(csv_path)
    assert result["rows"] == 1
    content = csv_path.read_bytes()
    assert content.startswith(b"\xef\xbb\xbf")
    decoded = content.decode("utf-8-sig")
    rows = list(csv.DictReader(StringIO(decoded)))
    assert rows[0]["发布状态"] == "INTERIM_COMPLETE"
    assert rows[0]["是否暂定"] == "false"
    assert rows[0]["已确认源份额数"] == "1"
    assert rows[0]["数据质量等级"] == "A"
    assert rows[0]["对象类型"] == "股票"
    assert rows[0]["计数口径"] == "基金产品"
    assert not list(published_config.export_dir.glob("*.tmp"))


@pytest.mark.parametrize(
    ("quality", "expected_total"),
    [("A", 1), ("B", 0), ("C", 0), ("D", 0), ("E", 0), ("all", 1)],
)
def test_fastapi_quality_filter_accepts_all_contract_values(
    published_config,
    quality: str,
    expected_total: int,
) -> None:
    with TestClient(create_app(published_config)) as client:
        response = client.get("/api/v1/quadrant", params={"quality": quality})

    assert response.status_code == 200
    assert response.json()["total"] == expected_total


@pytest.mark.parametrize("quality", ["F", "AB", "unknown"])
def test_fastapi_quality_filter_rejects_values_outside_contract(
    published_config,
    quality: str,
) -> None:
    with TestClient(create_app(published_config)) as client:
        response = client.get("/api/v1/quadrant", params={"quality": quality})

    assert response.status_code == 422
    assert response.json()["error"] == "invalid_parameter"
    assert response.json()["detail"] == "quality must be A, B, C, D, E, or all"


def test_fastapi_contract_smoke(published_config) -> None:
    with TestClient(create_app(published_config)) as client:
        assert client.get("/api/v1/meta").status_code == 200
        assert client.get("/api/v1/facets", params={"period": "2026Q1", "industry": "软件开发"}).json()["concepts"] == ["人工智能", "算力概念"]
        response = client.get("/api/v1/quadrant", params={"count_unit": "share", "concept": "人工智能"})
        assert response.status_code == 200
        assert response.json()["items"][0]["holder_count"] == 12
        industry = client.get("/api/v1/industries/软件开发", params={"period": "2026Q1"})
        assert industry.status_code == 200
        numeric_stock = client.get("/api/v1/stocks/600001", params={"period": "2026Q1"})
        assert numeric_stock.status_code == 200
        assert numeric_stock.json()["stock"]["stock_code"] == "600001.SH"
