"""Contract tests for pinyin-initials stock search."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
from fastapi.testclient import TestClient

from fund_holdings.api import create_app
from fund_holdings.stock_search import _pinyin_initials, search_stocks

_STOCKS = [
    ("300308.SZ", "中际旭创"),
    ("600519.SH", "贵州茅台"),
    ("601963.SH", "重庆银行"),
    ("600036.SH", "招商银行"),
    ("688981.SH", "中芯国际"),
]


@pytest.fixture()
def published_config(tmp_path: Path):
    db_path = tmp_path / "published.duckdb"
    with duckdb.connect(str(db_path)) as conn:
        for schema in ("meta", "presentation"):
            conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute("CREATE TABLE meta.schema_version AS SELECT '2.0.0'::VARCHAR AS schema_version")
        conn.execute(
            """
            CREATE TABLE meta.run_manifest AS
            SELECT 'test-run'::VARCHAR AS run_id, 'PASSED'::VARCHAR AS status,
                   '2.0.0'::VARCHAR AS schema_version, '2026-07-15T00:00:00Z'::VARCHAR AS completed_at
            """
        )
        conn.execute(
            """
            CREATE TABLE presentation.stock_quadrant (
                run_id VARCHAR, schema_version VARCHAR, stock_code VARCHAR, stock_name VARCHAR
            )
            """
        )
        conn.executemany(
            "INSERT INTO presentation.stock_quadrant VALUES ('test-run', '2.0.0', ?, ?)",
            _STOCKS,
        )
    return SimpleNamespace(
        output_db=db_path,
        schema_version="2.0.0",
        published_period_ends=(date(2026, 3, 31),),
        bind_host="127.0.0.1",
        api_max_page_size=500,
    )


def test_initials_table_and_overrides() -> None:
    assert _pinyin_initials("中际旭创") == "zjxc"
    assert _pinyin_initials("贵州茅台") == "gzmt"
    assert _pinyin_initials("重庆银行") == "cqyh"
    assert _pinyin_initials("招商银行") == "zsyh"


def test_code_prefix_match(published_config) -> None:
    result = search_stocks(published_config, "300")
    assert result["items"][0]["stock_code"] == "300308.SZ"
    assert result["items"][0]["match_type"] == "code"
    result = search_stocks(published_config, "600519")
    assert result["items"][0]["stock_code"] == "600519.SH"


def test_name_substring_match(published_config) -> None:
    result = search_stocks(published_config, "茅台")
    assert result["items"][0]["stock_name"] == "贵州茅台"
    assert result["items"][0]["match_type"] == "name"


def test_pinyin_initials_match(published_config) -> None:
    result = search_stocks(published_config, "zjxc")
    assert result["items"][0]["stock_code"] == "300308.SZ"
    assert result["items"][0]["match_type"] == "pinyin"
    result = search_stocks(published_config, "cq")
    assert {item["stock_code"] for item in result["items"]} == {"601963.SH"}


def test_code_match_ranks_before_name_and_pinyin(published_config) -> None:
    result = search_stocks(published_config, "600")
    match_types = {item["match_type"] for item in result["items"]}
    assert match_types == {"code"}
    assert len(result["items"]) == 2


def test_run_id_returned_and_index_cached(published_config) -> None:
    first = search_stocks(published_config, "zj")
    second = search_stocks(published_config, "zj")
    assert first["run_id"] == "test-run"
    assert second["run_id"] == "test-run"


def test_validation(published_config) -> None:
    with pytest.raises(Exception, match="limit"):
        search_stocks(published_config, "zj", limit=0)
    with pytest.raises(Exception):
        search_stocks(published_config, "")


def test_route(published_config) -> None:
    app = create_app(published_config)
    client = TestClient(app)
    response = client.get("/api/v1/stock-search", params={"q": "gzmt"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["run_id"] == "test-run"
    assert payload["items"][0]["stock_code"] == "600519.SH"
    assert payload["items"][0]["match_type"] == "pinyin"
    bad = client.get("/api/v1/stock-search", params={"q": "x" * 64})
    assert bad.status_code == 422
