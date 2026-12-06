"""Contract tests for the F10 Q2 stock-side evidence endpoints."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from fund_holdings.api import create_app
from fund_holdings.f10q2_queries import get_f10_q2_overview, get_f10_q2_stock


def _config(tmp_path: Path) -> dict:
    return {"output_db": str(tmp_path / "holdings_q2_provisional.duckdb")}


@pytest.fixture()
def sidecar(tmp_path: Path) -> dict:
    path = tmp_path / "f10_q2_stockside.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE SCHEMA meta")
        connection.execute("CREATE SCHEMA f10q2")
        connection.execute(
            """
            CREATE TABLE f10q2.org_summary AS
            SELECT * FROM (VALUES
                ('300308.SZ', '300308', '中际旭创', '2026-06-30', '00', '机构汇总', 2715, 260617281660.0, 18.40, 18.49, '减仓', -24969981, -110.6, 129550237889.0, 123.30, 260617281660.0),
                ('300308.SZ', '300308', '中际旭创', '2026-06-30', '01', '基金', 2714, 260616900660.0, 18.40, 18.49, '减仓', -24497681, -10.66, 129818960055.0, 123.30, 260616900660.0)
            ) t(SECUCODE, SECURITY_CODE, SECURITY_NAME_ABBR, REPORT_DATE, ORG_TYPE, ORG_TYPE_NAME,
                HOULD_NUM, HOLD_VALUE, TOTALSHARES_RATIO, FREESHARES_RATIO, HOLDCHA, HOLDCHA_NUM,
                HOLDCHA_RATIO, HOLDCHA_VALUE, QCHANGE_RATE, FREE_MARKET_CAP)
            """
        )
        connection.execute("ALTER TABLE f10q2.org_summary ADD COLUMN query_stock_code VARCHAR")
        connection.execute("UPDATE f10q2.org_summary SET query_stock_code = SECUCODE")
        connection.execute(
            """
            CREATE TABLE f10q2.fund_detail AS
            SELECT * FROM (VALUES
                ('300308.SZ', '300308', 'H001', '示例成长混合A', '华夏基金管理有限公司', '01', 18300000.0, 960000000.0, 3.2, 1.30, 1.29),
                ('300308.SZ', '300308', 'H002', '示例智造股票A', '易方达基金管理有限公司', '01', 15000000.0, 780000000.0, 2.6, 1.07, 1.06)
            ) t(query_stock_code, SECUCODE, HOLDER_CODE, HOLDER_NAME, PARENT_ORG_NAME, ORG_TYPE,
                TOTAL_SHARES, HOLD_VALUE, NETVALUE_RATIO, FREE_SHARES_RATIO, TOTAL_SHARES_RATIO)
            """
        )
        connection.execute("CREATE TABLE meta.build_info (key VARCHAR, value VARCHAR)")
        connection.execute("INSERT INTO meta.build_info VALUES ('report_date', '2026-06-30'), ('detail_stocks', '1')")
    return _config(tmp_path)


def test_overview_aggregates(sidecar: dict) -> None:
    overview = get_f10_q2_overview(sidecar)
    assert overview["authority_tier"] == "verification_only"
    assert overview["report_date"] == "2026-06-30"
    assert overview["summary"]["summary_stocks"] == 1
    assert overview["summary"]["fund_type_stocks"] == 1
    assert overview["detail"]["fund_detail_rows"] == 2
    assert overview["detail"]["detail_holders"] == 2


def test_stock_returns_summary_and_holders(sidecar: dict) -> None:
    result = get_f10_q2_stock(sidecar, "300308.SZ")
    assert result["authority_tier"] == "verification_only"
    assert len(result["org_summary"]) == 2
    assert result["has_fund_detail"] is True
    assert result["fund_holders_total"] == 2
    assert result["fund_holders"][0]["holder_name"] == "示例成长混合A"
    assert result["fund_holders"][0]["total_shares"] == 18300000.0


def test_stock_without_detail_is_empty_not_error(sidecar: dict) -> None:
    result = get_f10_q2_stock(sidecar, "600001.SH")
    assert result["org_summary"] == []
    assert result["has_fund_detail"] is False
    assert result["fund_holders_total"] == 0


def test_stock_code_validation(sidecar: dict) -> None:
    with pytest.raises(Exception, match="stock_code"):
        get_f10_q2_stock(sidecar, "300308;DROP TABLE")
    with pytest.raises(Exception, match="holder_limit"):
        get_f10_q2_stock(sidecar, "300308.SZ", holder_limit=0)


def test_routes(sidecar: dict) -> None:
    app = create_app(sidecar)
    client = TestClient(app)
    overview = client.get("/api/v1/f10/q2/overview")
    assert overview.status_code == 200
    assert overview.json()["authority_tier"] == "verification_only"
    stock = client.get("/api/v1/f10/q2/stocks/300308.SZ")
    assert stock.status_code == 200
    assert stock.json()["fund_holders_total"] == 2
    bad = client.get("/api/v1/f10/q2/stocks/not-a-code")
    assert bad.status_code == 422
    assert bad.json()["error"] == "invalid_parameter"
