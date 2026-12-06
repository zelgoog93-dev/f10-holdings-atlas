from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import duckdb
import pytest

from fund_holdings.company_tracking import fetch_company_tracking, normalize_holder_name


class MockCompanyHttp:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.urls: list[str] = []

    def __call__(self, url: str, payload: Mapping[str, object], _timeout: float) -> Mapping[str, object]:
        self.urls.append(url)
        captured = dict(payload)
        captured["params"] = dict(payload["params"])
        self.calls.append(captured)
        endpoint = payload["api_name"]
        responses = {
            "top10_holders": {
                "fields": ["ts_code", "ann_date", "end_date", "holder_name", "hold_amount", "hold_ratio", "holder_type"],
                "items": [["688120.SH", "20260710", "20260630", "  Alpha  基金 ", 100.0, 1.2, "C"]],
            },
            "top10_floatholders": {
                "fields": ["ts_code", "ann_date", "end_date", "holder_name", "hold_amount"],
                "items": [["688120.SH", "20260710", "20260630", "Beta 基金", 80.0]],
            },
            "stk_holdernumber": {
                "fields": ["ts_code", "ann_date", "end_date", "holder_num"],
                "items": [["688120.SH", "20260710", "20260630", 12345]],
            },
            "stk_holdertrade": {"fields": ["ts_code", "ann_date", "holder_name"], "items": []},
        }
        return {"code": 0, "data": responses[endpoint]}


def test_company_tracking_preserves_exact_holder_names_and_marks_empty_trades_indeterminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")
    http = MockCompanyHttp()

    result = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        http_post=http,
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )

    assert result["complete"] is True
    params = {call["api_name"]: call["params"] for call in http.calls}
    pagination = {"limit": 3000, "offset": 0}
    assert params["top10_holders"] == {"ts_code": "688120.SH", "period": "20260630", **pagination}
    assert params["top10_floatholders"] == {"ts_code": "688120.SH", "period": "20260630", **pagination}
    assert params["stk_holdernumber"] == {"ts_code": "688120.SH", "enddate": "20260630", **pagination}
    assert params["stk_holdertrade"] == {
        "ts_code": "688120.SH",
        "start_date": "20260401",
        "end_date": "20260630",
        **pagination,
    }
    assert set(http.urls) == {"https://api.tushare.pro"}

    raw_path = tmp_path / "raw" / "20260630" / "688120_SH" / "top10_holders.json"
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    assert raw["response"]["items"][0][3] == "  Alpha  基金 "
    assert raw["schema_version"] == 2
    assert raw["pagination"]["complete"] is True
    ledger = json.loads((tmp_path / "company_tracking_quality_ledger.json").read_text(encoding="utf-8"))
    trade_entry = ledger["stocks"]["688120.SH"]["stk_holdertrade"]
    assert trade_entry["status"] == "empty_response"
    assert trade_entry["absence_interpretation"] == "empty_provider_response_not_evidence_of_no_holder_trading"
    assert "unit-test-token" not in (tmp_path / "company_tracking_quality_ledger.json").read_text(encoding="utf-8")

    parquet_path = tmp_path / "normalized" / "20260630" / "top10_holders.parquet"
    with duckdb.connect(":memory:") as connection:
        row = connection.execute(
            "SELECT holder_name, holder_name_normalized, hold_amount FROM read_parquet(?)", [str(parquet_path)]
        ).fetchone()
    assert row == ("  Alpha  基金 ", "alpha 基金", 100.0)
    assert not list(tmp_path.rglob("*.duckdb"))

    resume_http = MockCompanyHttp()
    resumed = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        http_post=resume_http,
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )
    assert resumed["complete"] is True
    assert resume_http.calls == []
    resumed_ledger = json.loads((tmp_path / "company_tracking_quality_ledger.json").read_text(encoding="utf-8"))
    assert resumed_ledger["stocks"]["688120.SH"]["stk_holdertrade"]["absence_interpretation"] == (
        "empty_provider_response_not_evidence_of_no_holder_trading"
    )


def test_company_tracking_rejects_an_unbounded_universe_and_normalizes_separately(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")
    assert normalize_holder_name("  Alpha  基金 ") == "alpha 基金"
    with pytest.raises(ValueError, match="exceeding max_universe"):
        fetch_company_tracking(
            tmp_path,
            ["688120.SH", "000001.SZ"],
            "20260630",
            max_universe=1,
            http_post=MockCompanyHttp(),
            min_interval_seconds=0.0,
        )


@pytest.mark.parametrize(
    ("total_amount", "candidate_amounts", "expected_amount", "expected_reason"),
    [
        (100.0, (100.0, 99.0), 100.0, "exact_total_holder_amount_match"),
        (100.0, (101.0, 99.0), 99.0, "unique_float_amount_not_above_total_holder_amount"),
    ],
)
def test_company_tracking_resolves_float_holder_conflict_from_total_holder_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    total_amount: float,
    candidate_amounts: tuple[float, float],
    expected_amount: float,
    expected_reason: str,
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")

    class ConflictingFloatHttp(MockCompanyHttp):
        def __call__(self, url: str, payload: Mapping[str, object], timeout: float) -> Mapping[str, object]:
            endpoint = payload["api_name"]
            if endpoint == "top10_holders":
                return {
                    "code": 0,
                    "data": {
                        "fields": [
                            "ts_code",
                            "ann_date",
                            "end_date",
                            "holder_name",
                            "hold_amount",
                            "holder_type",
                        ],
                        "items": [["688120.SH", "20260710", "20260630", "Holder A", total_amount, "C"]],
                    },
                }
            if endpoint == "top10_floatholders":
                return {
                    "code": 0,
                    "data": {
                        "fields": [
                            "ts_code",
                            "ann_date",
                            "end_date",
                            "holder_name",
                            "hold_amount",
                            "holder_type",
                        ],
                        "items": [
                            ["688120.SH", "20260710", "20260630", "Holder A", amount, "C"]
                            for amount in candidate_amounts
                        ],
                    },
                }
            return super().__call__(url, payload, timeout)

    result = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        http_post=ConflictingFloatHttp(),
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )

    assert result["complete"] is True
    raw = json.loads(
        (tmp_path / "raw" / "20260630" / "688120_SH" / "top10_floatholders.json").read_text(
            encoding="utf-8"
        )
    )
    assert raw["pagination"]["raw_row_count"] == 2
    assert raw["pagination"]["row_count"] == 1
    assert raw["pagination"]["conflict_resolution_count"] == 1
    resolution = raw["pagination"]["conflict_resolutions"][0]
    assert resolution["reason"] == expected_reason
    assert resolution["reference_hold_amount"] == total_amount
    assert resolution["selected_row"]["hold_amount"] == expected_amount
    assert [row["hold_amount"] for row in resolution["candidate_rows"]] == list(candidate_amounts)
    with duckdb.connect(":memory:") as connection:
        amount = connection.execute(
            "SELECT hold_amount FROM read_parquet(?)",
            [str(tmp_path / "normalized" / "20260630" / "top10_floatholders.parquet")],
        ).fetchone()[0]
    assert amount == expected_amount


def test_company_tracking_rejects_ambiguous_float_holder_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")

    class AmbiguousFloatHttp(MockCompanyHttp):
        def __call__(self, url: str, payload: Mapping[str, object], timeout: float) -> Mapping[str, object]:
            endpoint = payload["api_name"]
            if endpoint == "top10_holders":
                return {
                    "code": 0,
                    "data": {
                        "fields": [
                            "ts_code",
                            "ann_date",
                            "end_date",
                            "holder_name",
                            "hold_amount",
                            "holder_type",
                        ],
                        "items": [["688120.SH", "20260710", "20260630", "Holder A", 100.0, "C"]],
                    },
                }
            if endpoint == "top10_floatholders":
                return {
                    "code": 0,
                    "data": {
                        "fields": [
                            "ts_code",
                            "ann_date",
                            "end_date",
                            "holder_name",
                            "hold_amount",
                            "holder_type",
                        ],
                        "items": [
                            ["688120.SH", "20260710", "20260630", "Holder A", 99.0, "C"],
                            ["688120.SH", "20260710", "20260630", "Holder A", 98.0, "C"],
                        ],
                    },
                }
            return super().__call__(url, payload, timeout)

    result = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        http_post=AmbiguousFloatHttp(),
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )

    assert result["complete"] is False
    assert "conflicting duplicate key" in result["failed"]["688120.SH"]["top10_floatholders"]
    assert not (
        tmp_path / "raw" / "20260630" / "688120_SH" / "top10_floatholders.json"
    ).exists()


def test_company_tracking_keeps_distinct_holdertrade_rows_with_same_legacy_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")

    class DistinctTradeHttp(MockCompanyHttp):
        def __call__(self, url: str, payload: Mapping[str, object], timeout: float) -> Mapping[str, object]:
            if payload["api_name"] != "stk_holdertrade":
                return super().__call__(url, payload, timeout)
            return {
                "code": 0,
                "data": {
                    "fields": [
                        "ts_code",
                        "ann_date",
                        "holder_name",
                        "holder_type",
                        "in_de",
                        "change_vol",
                        "change_ratio",
                        "after_share",
                        "after_ratio",
                        "avg_price",
                        "total_share",
                        "begin_date",
                        "close_date",
                    ],
                    "items": [
                        [
                            "688120.SH",
                            "20260710",
                            "Holder A",
                            "C",
                            "IN",
                            100.0,
                            1.0,
                            1000.0,
                            2.0,
                            10.0,
                            5000.0,
                            "20260701",
                            "20260708",
                        ],
                        [
                            "688120.SH",
                            "20260710",
                            "Holder A",
                            "C",
                            "IN",
                            100.0,
                            1.0,
                            1100.0,
                            2.2,
                            10.0,
                            5000.0,
                            "20260701",
                            "20260708",
                        ],
                    ],
                },
            }

    result = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        http_post=DistinctTradeHttp(),
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )

    assert result["complete"] is True
    raw = json.loads(
        (tmp_path / "raw" / "20260630" / "688120_SH" / "stk_holdertrade.json").read_text(encoding="utf-8")
    )
    assert raw["pagination"]["raw_row_count"] == 2
    assert raw["pagination"]["row_count"] == 2
    with duckdb.connect(":memory:") as connection:
        count = connection.execute(
            "SELECT count(*) FROM read_parquet(?)",
            [str(tmp_path / "normalized" / "20260630" / "stk_holdertrade.parquet")],
        ).fetchone()[0]
    assert count == 2


def test_company_tracking_refetches_only_when_the_query_window_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")
    first = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        trade_end_date="20260715",
        http_post=MockCompanyHttp(),
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )
    assert first["complete"] is True

    refresh_http = MockCompanyHttp()
    second = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        trade_end_date="20260731",
        http_post=refresh_http,
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )

    assert second["complete"] is True
    assert [call["api_name"] for call in refresh_http.calls] == ["stk_holdertrade"]


def test_company_tracking_ledger_is_scoped_to_current_stock_universe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")
    first = fetch_company_tracking(
        tmp_path,
        ["688120.SH", "000001.SZ"],
        "20260630",
        max_universe=2,
        http_post=MockCompanyHttp(),
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )
    assert first["complete"] is True

    second = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        max_universe=1,
        http_post=MockCompanyHttp(),
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )
    assert second["complete"] is True

    ledger = json.loads((tmp_path / "company_tracking_quality_ledger.json").read_text(encoding="utf-8"))
    assert set(ledger["stocks"]) == {"688120.SH"}


class PagedCompanyHttp:
    holder_fields = [
        "ts_code",
        "ann_date",
        "end_date",
        "holder_name",
        "hold_amount",
        "hold_ratio",
        "holder_type",
    ]
    holder_rows = [
        ["688120.SH", "20260710", "20260630", "Holder A", 100.0, 1.0, "C"],
        ["688120.SH", "20260710", "20260630", "Holder B", 90.0, 0.9, "C"],
        ["688120.SH", "20260710", "20260630", "Holder C", 80.0, 0.8, "P"],
    ]

    def __init__(self, *, repeat_holder_page: bool = False) -> None:
        self.calls: list[dict] = []
        self.repeat_holder_page = repeat_holder_page

    def __call__(self, _url: str, payload: Mapping[str, object], _timeout: float) -> Mapping[str, object]:
        captured = dict(payload)
        captured["params"] = dict(payload["params"])
        self.calls.append(captured)
        endpoint = str(payload["api_name"])
        params = captured["params"]
        offset = int(params["offset"])
        limit = int(params["limit"])
        if endpoint == "top10_holders":
            if self.repeat_holder_page and offset:
                offset = 0
            items = self.holder_rows[offset : offset + limit]
            return {"code": 0, "data": {"fields": self.holder_fields, "items": items}}
        return {"code": 0, "data": {"fields": [], "items": []}}


def test_company_endpoints_paginate_past_page_size_without_row_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")
    http = PagedCompanyHttp()

    result = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        page_size=2,
        max_pages=3,
        min_interval_seconds=0.0,
        retry_backoff_seconds=0,
        http_post=http,
    )

    assert result["complete"] is True
    holder_calls = [call for call in http.calls if call["api_name"] == "top10_holders"]
    assert [call["params"]["offset"] for call in holder_calls] == [0, 2]
    raw_path = tmp_path / "raw" / "20260630" / "688120_SH" / "top10_holders.json"
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    assert len(raw["response"]["items"]) == 3
    assert raw["pagination"]["page_count"] == 2
    assert raw["pagination"]["row_count"] == 3
    with duckdb.connect(":memory:") as connection:
        count = connection.execute(
            "SELECT count(*) FROM read_parquet(?)",
            [str(tmp_path / "normalized" / "20260630" / "top10_holders.parquet")],
        ).fetchone()[0]
    assert count == 3


def test_company_pagination_rejects_a_repeated_page_and_does_not_publish_raw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")
    result = fetch_company_tracking(
        tmp_path,
        ["688120.SH"],
        "20260630",
        page_size=2,
        max_pages=3,
        min_interval_seconds=0.0,
        retry_backoff_seconds=0,
        http_post=PagedCompanyHttp(repeat_holder_page=True),
    )

    assert result["complete"] is False
    assert "repeated a page" in result["failed"]["688120.SH"]["top10_holders"]
    assert not (
        tmp_path / "raw" / "20260630" / "688120_SH" / "top10_holders.json"
    ).exists()
