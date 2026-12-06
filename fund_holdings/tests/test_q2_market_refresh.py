from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from fund_holdings.market_refresh import MARKET_COLUMNS, refresh_market_cache


class MockTushareHttp:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.urls: list[str] = []
        self.daily_attempts = 0

    def __call__(self, url: str, payload: Mapping[str, object], _timeout: float) -> Mapping[str, object]:
        self.urls.append(url)
        captured = dict(payload)
        captured["params"] = dict(payload["params"])
        self.calls.append(captured)
        api_name = payload["api_name"]
        if api_name == "trade_cal":
            return {
                "code": 0,
                "data": {
                    "fields": ["exchange", "cal_date", "is_open", "pretrade_date"],
                    "items": [["SSE", "20260630", "1", "20260629"]],
                },
            }
        if api_name == "daily":
            self.daily_attempts += 1
            if self.daily_attempts == 1:
                raise OSError("temporary provider outage")
            return {
                "code": 0,
                "data": {
                    "fields": ["ts_code", "trade_date", "close", "pre_close", "pct_chg", "vol", "amount"],
                    "items": [["688120.SH", "20260630", 20.0, 19.0, 1.0, 10.0, 200.0]],
                },
            }
        if api_name == "daily_basic":
            return {
                "code": 0,
                "data": {
                    "fields": [
                        "ts_code", "trade_date", "total_share", "float_share", "free_share", "total_mv",
                        "circ_mv", "turnover_rate", "turnover_rate_f", "volume_ratio", "pe_ttm", "pb",
                    ],
                    "items": [["688120.SH", "20260630", 100.0, 80.0, 60.0, 2000.0, 1600.0, 1.0, 1.1, 0.8, 15.0, 2.0]],
                },
            }
        if api_name == "adj_factor":
            return {
                "code": 0,
                "data": {"fields": ["ts_code", "trade_date", "adj_factor"], "items": [["688120.SH", "20260630", 3.0]]},
            }
        raise AssertionError(f"unexpected endpoint {api_name!r}")


def test_refresh_market_cache_uses_trade_calendar_retries_and_resumes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")
    http = MockTushareHttp()

    result = refresh_market_cache(
        tmp_path,
        "2026-06-30",
        "20260630",
        max_attempts=2,
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
        http_post=http,
    )

    assert result["complete"] is True
    assert result["fetched"] == ["20260630"]
    assert http.daily_attempts == 2
    assert [call["api_name"] for call in http.calls] == ["trade_cal", "daily", "daily", "daily_basic", "adj_factor"]
    assert all(call["token"] == "unit-test-token" for call in http.calls)
    assert set(http.urls) == {"https://api.tushare.pro"}

    market_path = tmp_path / "market_20260630.csv"
    with market_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert tuple(rows[0]) == MARKET_COLUMNS
    assert rows == [{column: str(value) for column, value in zip(MARKET_COLUMNS, [
        "688120.SH", "20260630", 20.0, 19.0, 1.0, 10.0, 200.0, 100.0, 80.0, 60.0,
        2000.0, 1600.0, 1.0, 1.1, 0.8, 15.0, 2.0, 3.0,
    ], strict=True)}]
    ledger = json.loads((tmp_path / "market_refresh_ledger.json").read_text(encoding="utf-8"))
    assert ledger["days"]["20260630"]["status"] == "fetched"
    assert len(ledger["days"]["20260630"]["sha256"]) == 64
    assert ledger["days"]["20260630"]["pagination"]["daily"]["page_count"] == 1
    assert len(ledger["calendar"]["20260630"]["sha256"]) == 64
    assert "unit-test-token" not in (tmp_path / "market_refresh_ledger.json").read_text(encoding="utf-8")

    resumed_http = MockTushareHttp()
    resumed = refresh_market_cache(
        tmp_path,
        "20260630",
        "20260630",
        http_post=resumed_http,
        retry_backoff_seconds=0,
        min_interval_seconds=0.0,
    )
    assert resumed["skipped"] == ["20260630"]
    assert [call["api_name"] for call in resumed_http.calls] == ["trade_cal"]
    assert not list(tmp_path.glob("*.tmp"))


def test_refresh_market_cache_requires_an_environment_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="TUSHARE_TOKEN"):
        refresh_market_cache(
            tmp_path,
            "20260630",
            "20260630",
            http_post=MockTushareHttp(),
            min_interval_seconds=0.0,
        )


class PagedMarketHttp:
    codes = ("000001.SZ", "600000.SH", "688120.SH")

    def __init__(self, *, repeat_daily_page: bool = False) -> None:
        self.calls: list[dict] = []
        self.repeat_daily_page = repeat_daily_page

    def __call__(self, _url: str, payload: Mapping[str, object], _timeout: float) -> Mapping[str, object]:
        captured = dict(payload)
        captured["params"] = dict(payload["params"])
        self.calls.append(captured)
        endpoint = str(payload["api_name"])
        if endpoint == "trade_cal":
            return {
                "code": 0,
                "data": {
                    "fields": ["exchange", "cal_date", "is_open", "pretrade_date"],
                    "items": [["SSE", "20260630", "1", "20260629"]],
                },
            }

        params = captured["params"]
        offset = int(params["offset"])
        limit = int(params["limit"])
        if endpoint == "daily" and self.repeat_daily_page and offset:
            offset = 0
        fields = str(payload["fields"]).split(",")
        rows = [self._row(endpoint, code, index) for index, code in enumerate(self.codes, start=1)]
        page = rows[offset : offset + limit]
        return {"code": 0, "data": {"fields": fields, "items": [[row.get(field) for field in fields] for row in page]}}

    @staticmethod
    def _row(endpoint: str, code: str, index: int) -> dict[str, object]:
        identity = {"ts_code": code, "trade_date": "20260630"}
        if endpoint == "daily":
            return {
                **identity,
                "close": 10.0 + index,
                "pre_close": 9.0 + index,
                "pct_chg": 1.0,
                "vol": 100.0,
                "amount": 1000.0,
            }
        if endpoint == "daily_basic":
            return {
                **identity,
                "total_share": 100.0,
                "float_share": 80.0,
                "free_share": 60.0,
                "total_mv": 2000.0,
                "circ_mv": 1600.0,
                "turnover_rate": 1.0,
                "turnover_rate_f": 1.1,
                "volume_ratio": 0.8,
                "pe_ttm": 15.0,
                "pb": 2.0,
            }
        if endpoint == "adj_factor":
            return {**identity, "adj_factor": 3.0}
        raise AssertionError(f"unexpected endpoint {endpoint!r}")


def test_market_endpoints_paginate_past_page_size_without_row_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")
    http = PagedMarketHttp()

    result = refresh_market_cache(
        tmp_path,
        "20260630",
        "20260630",
        page_size=2,
        max_pages=3,
        min_interval_seconds=0.0,
        retry_backoff_seconds=0,
        http_post=http,
    )

    assert result["complete"] is True
    with (tmp_path / "market_20260630.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["ts_code"] for row in rows] == list(PagedMarketHttp.codes)
    for endpoint in ("daily", "daily_basic", "adj_factor"):
        assert [call["params"]["offset"] for call in http.calls if call["api_name"] == endpoint] == [0, 2]
    ledger = json.loads((tmp_path / "market_refresh_ledger.json").read_text(encoding="utf-8"))
    pagination = ledger["days"]["20260630"]["pagination"]
    assert {endpoint: pagination[endpoint]["row_count"] for endpoint in pagination} == {
        "daily": 3,
        "daily_basic": 3,
        "adj_factor": 3,
    }
    assert all(pagination[endpoint]["page_count"] == 2 for endpoint in pagination)


def test_market_pagination_rejects_a_repeated_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")
    result = refresh_market_cache(
        tmp_path,
        "20260630",
        "20260630",
        page_size=2,
        max_pages=3,
        min_interval_seconds=0.0,
        retry_backoff_seconds=0,
        http_post=PagedMarketHttp(repeat_daily_page=True),
    )

    assert result["complete"] is False
    assert "repeated a page" in result["failed"]["20260630"]
    assert not (tmp_path / "market_20260630.csv").exists()
