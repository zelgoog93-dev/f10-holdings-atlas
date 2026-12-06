import csv
from datetime import date
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import duckdb

from fund_holdings.report import (
    _canonical_stock_export_sql,
    _configured_max_period,
    _copy_query,
    _release_boundary_notice,
    _release_title_suffix,
    _watch_reason_cn,
)


def test_watch_reason_is_rendered_as_readable_chinese() -> None:
    assert _watch_reason_cn(
        "quality_grade_ok;x_product_ok;net_observed_capital_flow_qfq_not_positive;holder_product_count_below_5"
    ) == "质量为 A/B；净增持为正；可观测净增持金额未转正；持有产品数少于 5"


def test_unknown_watch_reason_is_preserved_for_auditability() -> None:
    assert _watch_reason_cn("quality_grade_ok;future_rule") == "质量为 A/B；future_rule"


def test_report_period_gate_comes_from_release_config() -> None:
    assert _configured_max_period({"release": {"max_period_end": "2026-06-30"}}) == date(2026, 6, 30)
    assert _configured_max_period(SimpleNamespace(max_period_end=date(2026, 3, 31))) == date(2026, 3, 31)


def test_partial_release_is_explicit_and_disables_false_exit_interpretation() -> None:
    metadata = {
        "release_status": "FETCHED_PARTIAL",
        "is_provisional": True,
        "coverage_as_of": "2026-07-16T06:00:00Z",
        "confirmed_count": 14,
        "share_universe_count": 8086,
        "confirmed_ratio": 14 / 8086,
        "exit_interpretation_enabled": False,
    }
    notice = _release_boundary_notice(metadata, "2026Q2")
    assert "14/8,086" in notice
    assert "不得生成退出动作" in notice
    assert _release_title_suffix("FETCHED_PARTIAL", True) == "（部分披露暂定）"
    assert _release_title_suffix("INTERIM_COMPLETE", False) == ""


def test_report_csv_and_parquet_embed_release_metadata(tmp_path: Path) -> None:
    metadata = {
        "release_status": "FETCHED_PARTIAL",
        "is_provisional": True,
        "coverage_as_of": "2026-07-16T06:15:00Z",
        "share_universe_count": 11_164,
        "product_universe_count": 5_548,
        "confirmed_count": 14,
        "confirmed_ratio": 14 / 11_164,
        "disclosed_with_a_share_count": 14,
        "disclosed_with_a_share_ratio": 14 / 11_164,
        "not_available_count": 11_150,
        "not_available_ratio": 11_150 / 11_164,
        "failed_count": 0,
        "failed_ratio": 0.0,
    }
    csv_path = tmp_path / "report.csv"
    parquet_path = tmp_path / "report.parquet"
    with duckdb.connect() as conn:
        conn.execute("CREATE SCHEMA presentation")
        conn.execute(
            """
            CREATE TABLE presentation.stock_quadrant AS
            SELECT DATE '2026-06-30' AS report_period_end,
                   '688001.SH'::VARCHAR AS stock_code,
                   '科创样例'::VARCHAR AS stock_name,
                   '半导体'::VARCHAR AS industry_l2_name,
                   'A'::VARCHAR AS quality_grade,
                   TRUE AS watch_pool_eligible,
                   1::BIGINT AS x_product,
                   100.0::DOUBLE AS net_observed_capital_flow_qfq,
                   2::BIGINT AS holder_product_count
            """
        )
        columns = {row[0].lower() for row in conn.execute("DESCRIBE presentation.stock_quadrant").fetchall()}
        sql = _canonical_stock_export_sql(date(2026, 6, 30), columns, metadata)
        _copy_query(conn, sql, csv_path, "csv")
        _copy_query(conn, sql, parquet_path, "parquet")
        parquet_row = conn.execute(
            'SELECT "发布状态", "是否暂定", "已确认源份额数", "质量等级" FROM read_parquet(?)',
            [str(parquet_path)],
        ).fetchone()

    csv_rows = list(csv.DictReader(StringIO(csv_path.read_text(encoding="utf-8"))))
    assert csv_rows[0]["发布状态"] == "FETCHED_PARTIAL"
    assert csv_rows[0]["是否暂定"].lower() == "true"
    assert csv_rows[0]["已确认源份额数"] == "14"
    assert csv_rows[0]["质量等级"] == "A"
    assert parquet_row == ("FETCHED_PARTIAL", True, 14, "A")
