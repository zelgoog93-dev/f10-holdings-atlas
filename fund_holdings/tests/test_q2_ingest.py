from __future__ import annotations

import json
from pathlib import Path
from urllib.error import URLError

import duckdb
import pytest

from fund_holdings import ingest


def test_target_period_null_security_rows_are_not_confirmed_zero_holdings(tmp_path) -> None:
    fund_dir = tmp_path / "funds"
    fund_dir.mkdir()
    record = ingest._record_response(
        fund_id="000001.OF", fund={"ts_code": "000001.OF"},
        fields=list(ingest.PORTFOLIO_FIELDS),
        items=[["000001.OF", "20260831", "20260630", None, None, None, None, None]],
        source="fallback", period="2026-06-30", fund_dir=fund_dir, retries=0,
    )
    assert record["coverage_status"] == "CALL_FAILED"
    assert record["error_category"] == "MISSING_SECURITY_KEY"


def test_one_valid_stock_does_not_hide_a_malformed_security_row(tmp_path) -> None:
    fund_dir = tmp_path / "funds"
    fund_dir.mkdir()
    record = ingest._record_response(
        fund_id="000001.OF", fund={}, fields=list(ingest.PORTFOLIO_FIELDS),
        items=[_portfolio_row("000001.OF", "600001.SH"),
               ["000001.OF", "20260831", "20260630", None, None, None, None, None]],
        source="fallback", period="2026-06-30", fund_dir=fund_dir, retries=0,
    )
    assert record["coverage_status"] == "CALL_FAILED"


def test_fallback_requires_terminal_page_and_rejects_repeated_pages(monkeypatch) -> None:
    calls = []
    pages = [[_portfolio_row("000001.OF", "600001.SH"),
              _portfolio_row("000001.OF", "000002.SZ")],
             [_portfolio_row("000001.OF", "300003.SZ")]]

    def fake_call(**kwargs):
        calls.append(kwargs["params"])
        return list(ingest.PORTFOLIO_FIELDS), pages[len(calls) - 1], 0

    monkeypatch.setattr(ingest, "PORTFOLIO_PAGE_SIZE", 2)
    monkeypatch.setattr(ingest, "_call_with_retry", fake_call)
    kwargs = {"token": "test-secret", "fund_id": "000001.OF",
              "limiter": ingest.GlobalRateLimiter(0), "retries": 0,
              "backoff_seconds": 0, "timeout_seconds": 1}
    _, items, _ = ingest._fetch_fund_portfolio_pages(**kwargs)
    assert len(items) == 3
    assert [call["offset"] for call in calls] == [0, 2]
    calls.clear()
    pages[1] = pages[0]
    with pytest.raises(ingest.TushareRequestError, match="PAGINATION_ANOMALY"):
        ingest._fetch_fund_portfolio_pages(**kwargs)


def test_fallback_rejects_wrong_share_response(monkeypatch) -> None:
    monkeypatch.setattr(ingest, "_call_with_retry", lambda **kwargs: (
        list(ingest.PORTFOLIO_FIELDS), [_portfolio_row("000002.OF", "600001.SH")], 0,
    ))
    with pytest.raises(ingest.TushareRequestError, match="WRONG_FUND_RESPONSE"):
        ingest._fetch_fund_portfolio_pages(
            token="test-secret", fund_id="000001.OF", limiter=ingest.GlobalRateLimiter(0),
            retries=0, backoff_seconds=0, timeout_seconds=1,
        )


class _Response:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


def _payload(fields: tuple[str, ...], rows: list[list[object]]) -> dict:
    return {"code": 0, "data": {"fields": list(fields), "items": rows}}


def _portfolio_row(fund_id: str, symbol: str) -> list[object]:
    return [fund_id, "20260715", "20260630", symbol, 1000.0, 100.0, 0.2, 0.1]


def _fund_basic_row(
    fund_id: str,
    name: str,
    fund_type: str,
    status: str,
    *,
    found_date: str = "20200101",
    due_date: str = "",
    list_date: str = "20200102",
    delist_date: str = "",
    invest_type: str = "主动型",
    market: str = "E",
) -> list[object]:
    values = {
        "ts_code": fund_id,
        "name": name,
        "management": "管理人",
        "fund_type": fund_type,
        "status": status,
        "found_date": found_date,
        "due_date": due_date,
        "list_date": list_date,
        "delist_date": delist_date,
        "invest_type": invest_type,
        "market": market,
    }
    return [values[field] for field in ingest.FUND_BASIC_FIELDS]


def _run(
    tmp_path: Path,
    *,
    fallback_mode: str = "none",
    page_size: int = 2,
    schema_db: Path | None = None,
    metadata_db: Path | None = None,
) -> dict:
    return ingest.fetch_q2(
        raw_dir=tmp_path / "raw",
        ledger_path=tmp_path / "ledger.jsonl",
        snapshot_path=tmp_path / "snapshot.parquet",
        coverage_path=tmp_path / "coverage.parquet",
        schema_db=schema_db,
        metadata_db=metadata_db,
        concurrency=4,
        retries=2,
        backoff_seconds=0,
        min_interval_seconds=0,
        page_size=page_size,
        timeout_seconds=1,
        fallback_mode=fallback_mode,
    )


def test_fund_basic_paginates_until_a_short_page(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict] = []
    fund_rows = [
        _fund_basic_row(f"00000{index}.OF", f"基金{index}", "股票型", "L")
        for index in range(1, 6)
    ]

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        calls.append(payload)
        if payload["api_name"] == "fund_basic":
            params = payload["params"]
            if params["market"] == "O":
                return _Response(_payload(ingest.FUND_BASIC_FIELDS, []))
            offset = int(params["offset"])
            limit = int(params["limit"])
            return _Response(_payload(ingest.FUND_BASIC_FIELDS, fund_rows[offset : offset + limit]))
        return _Response(_payload(ingest.PORTFOLIO_FIELDS, []))

    monkeypatch.setenv("TUSHARE_TOKEN", "test-secret")
    monkeypatch.setattr(ingest, "urlopen", fake_urlopen)
    monkeypatch.setattr(ingest, "FUND_BASIC_PAGE_SIZE", 2)

    result = _run(tmp_path, page_size=5000)

    basic_calls = [call for call in calls if call["api_name"] == "fund_basic"]
    assert [call["params"] for call in basic_calls] == [
        {"market": "E", "limit": 2, "offset": 0},
        {"market": "E", "limit": 2, "offset": 2},
        {"market": "E", "limit": 2, "offset": 4},
        {"market": "O", "limit": 2, "offset": 0},
    ]
    assert result["fund_basic_row_count"] == 5
    assert result["fund_count"] == 5


def test_fund_basic_rejects_a_repeated_page(tmp_path: Path, monkeypatch) -> None:
    repeated_rows = [
        _fund_basic_row("000001.OF", "基金一", "股票型", "L"),
        _fund_basic_row("000002.OF", "基金二", "股票型", "L"),
    ]

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        if payload["api_name"] == "fund_basic":
            rows = repeated_rows if payload["params"]["market"] == "E" else []
            return _Response(_payload(ingest.FUND_BASIC_FIELDS, rows))
        return _Response(_payload(ingest.PORTFOLIO_FIELDS, []))

    monkeypatch.setenv("TUSHARE_TOKEN", "test-secret")
    monkeypatch.setattr(ingest, "urlopen", fake_urlopen)
    monkeypatch.setattr(ingest, "FUND_BASIC_PAGE_SIZE", 2)

    with pytest.raises(RuntimeError, match="fund_basic repeated a page"):
        _run(tmp_path, page_size=5000)


def test_batch_offset_probe_uses_per_fund_fallback_and_writes_legacy_snapshot(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict] = []
    fund_rows = [
        _fund_basic_row("000001.OF", "基金一", "股票型", "L"),
        _fund_basic_row("000002.OF", "基金二", "混合型", "L"),
        _fund_basic_row("000003.OF", "基金三", "股票型", "L"),
    ]
    first_page = [_portfolio_row("000001.OF", "600001.SH"), _portfolio_row("000002.OF", "000002.SZ")]

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        calls.append(payload)
        if len(calls) == 1:
            raise URLError("temporary")
        if payload["api_name"] == "fund_basic":
            return _Response(_payload(ingest.FUND_BASIC_FIELDS, fund_rows if payload["params"]["market"] == "E" else []))
        params = payload["params"]
        if "period" in params and "ts_code" not in params:
            return _Response(_payload(ingest.PORTFOLIO_FIELDS, first_page))
        assert params["period"] == "20260630"
        symbols = {
            "000001.OF": "600001.SH",
            "000002.OF": "000002.SZ",
            "000003.OF": "300003.SZ",
        }
        assert params["ts_code"] in symbols
        return _Response(
            _payload(ingest.PORTFOLIO_FIELDS, [_portfolio_row(params["ts_code"], symbols[params["ts_code"]])])
        )

    monkeypatch.setenv("TUSHARE_TOKEN", "test-secret")
    monkeypatch.setattr(ingest, "urlopen", fake_urlopen)

    result = _run(tmp_path, fallback_mode="all")

    assert result["batch_pagination"] == "offset_ignored_response_hash"
    assert result["fund_basic_retries"] == 1
    assert result["fallback_requested"] == 3
    assert result["coverage"] == {"DISCLOSED_WITH_A_SHARE_ROWS": 3}
    assert "test-secret" not in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")
    with duckdb.connect() as conn:
        columns = [
            row[0]
            for row in conn.execute(f"DESCRIBE SELECT * FROM read_parquet('{(tmp_path / 'snapshot.parquet').as_posix()}')").fetchall()
        ]
        assert columns == [name for name, _ in ingest.LEGACY_SNAPSHOT_SCHEMA]
        assert conn.execute(f"SELECT count(*) FROM read_parquet('{(tmp_path / 'snapshot.parquet').as_posix()}')").fetchone() == (3,)
        statuses = conn.execute(
            f"SELECT coverage_status, disclosure_confirmed FROM read_parquet('{(tmp_path / 'coverage.parquet').as_posix()}') ORDER BY fund_share_code"
        ).fetchall()
    assert statuses == [("DISCLOSED_WITH_A_SHARE_ROWS", True)] * 3


def test_empty_is_retried_and_corrupt_published_hash_is_not_resumed(tmp_path: Path, monkeypatch) -> None:
    fallback_calls = 0

    def fake_urlopen(request, timeout):
        nonlocal fallback_calls
        payload = json.loads(request.data.decode("utf-8"))
        if payload["api_name"] == "fund_basic":
            rows = [_fund_basic_row("000001.OF", "基金一", "股票型", "L")] if payload["params"]["market"] == "E" else []
            return _Response(_payload(ingest.FUND_BASIC_FIELDS, rows))
        if "ts_code" not in payload["params"]:
            return _Response(_payload(ingest.PORTFOLIO_FIELDS, []))
        fallback_calls += 1
        rows = [] if fallback_calls == 1 else [_portfolio_row("000001.OF", "600001.SH")]
        return _Response(_payload(ingest.PORTFOLIO_FIELDS, rows))

    monkeypatch.setenv("TUSHARE_TOKEN", "test-secret")
    monkeypatch.setattr(ingest, "urlopen", fake_urlopen)

    first = _run(tmp_path, fallback_mode="all")
    assert first["coverage"] == {"NOT_AVAILABLE": 1}
    assert fallback_calls == 1

    second = _run(tmp_path, fallback_mode="all")
    assert second["coverage"] == {"DISCLOSED_WITH_A_SHARE_ROWS": 1}
    assert fallback_calls == 2
    raw_json = tmp_path / "raw" / "20260630" / "funds" / "000001.OF.json"
    raw_json.write_text("{}", encoding="utf-8")

    third = _run(tmp_path, fallback_mode="all")
    assert third["coverage"] == {"DISCLOSED_WITH_A_SHARE_ROWS": 1}
    assert fallback_calls == 3


def test_default_none_marks_bulk_absent_funds_not_requested_without_raw_payload(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict] = []

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        calls.append(payload)
        if payload["api_name"] == "fund_basic":
            rows = (
                [
                    _fund_basic_row("000001.OF", "基金一", "股票型", "L"),
                    _fund_basic_row("000002.OF", "基金二", "混合型", "L"),
                    _fund_basic_row("000003.OF", "基金三", "股票型", "L"),
                ]
                if payload["params"]["market"] == "E"
                else []
            )
            return _Response(_payload(ingest.FUND_BASIC_FIELDS, rows))
        assert "ts_code" not in payload["params"]
        return _Response(
            _payload(
                ingest.PORTFOLIO_FIELDS,
                [_portfolio_row("000001.OF", "600001.SH"), _portfolio_row("000002.OF", "000002.SZ")],
            )
        )

    monkeypatch.setenv("TUSHARE_TOKEN", "test-secret")
    monkeypatch.setattr(ingest, "urlopen", fake_urlopen)

    result = _run(tmp_path, page_size=5000)

    assert result["fallback_mode"] == "none"
    assert result["fallback_requested"] == 0
    assert result["not_requested"] == 1
    assert result["coverage"] == {"DISCLOSED_WITH_A_SHARE_ROWS": 2, "NOT_AVAILABLE": 1}
    assert not any("ts_code" in call["params"] for call in calls if call["api_name"] == "fund_portfolio")
    missing = ingest.TaskLedger(tmp_path / "ledger.jsonl").latest()["000003.OF"]
    assert missing["request_state"] == "NOT_REQUESTED"
    assert missing["coverage_status"] == "NOT_AVAILABLE"
    assert "raw_json" not in missing
    with duckdb.connect() as conn:
        rows = conn.execute(f"SELECT count(*) FROM read_parquet('{(tmp_path / 'snapshot.parquet').as_posix()}')").fetchone()
    assert rows == (2,)


def test_q2_denominator_filters_termination_and_unions_new_batch_disclosures(tmp_path: Path, monkeypatch) -> None:
    schema_db = tmp_path / "q1.duckdb"
    with duckdb.connect(str(schema_db)) as conn:
        conn.execute("CREATE SCHEMA core")
        conn.execute(
            """
            CREATE TABLE core.fact_share_stock_disclosure AS
            SELECT '000002.OF'::VARCHAR AS fund_share_code,
                   '已终止基金'::VARCHAR AS share_name,
                   '管理人'::VARCHAR AS fund_company_namespace
            """
        )

    basic_rows = [
        _fund_basic_row("000001.OF", "活跃基金", "股票型", "L"),
        _fund_basic_row("000002.OF", "已终止基金", "混合型", "D", delist_date="20260629"),
        _fund_basic_row("000003.OF", "期后退市基金", "混合型", "D", delist_date="20260701"),
        _fund_basic_row("000004.OF", "债券基金", "债券型", "L"),
    ]

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        if payload["api_name"] == "fund_basic":
            rows = basic_rows if payload["params"]["market"] == "E" else []
            return _Response(_payload(ingest.FUND_BASIC_FIELDS, rows))
        assert "ts_code" not in payload["params"]
        return _Response(
            _payload(
                ingest.PORTFOLIO_FIELDS,
                [_portfolio_row("000001.OF", "600001.SH"), _portfolio_row("000099.OF", "300099.SZ")],
            )
        )

    monkeypatch.setenv("TUSHARE_TOKEN", "test-secret")
    monkeypatch.setattr(ingest, "urlopen", fake_urlopen)

    result = _run(tmp_path, page_size=5000, schema_db=schema_db)

    assert result["fund_basic_row_count"] == 4
    assert result["fund_basic_eligible_count"] == 2
    assert result["fund_basic_eligible_status_counts"] == {"D": 1, "L": 1}
    assert result["batch_disclosed_addition_count"] == 1
    assert result["fund_count"] == 3
    assert result["universe_excluded_count"] == 2
    assert result["universe_exclusion_counts"] == {
        "delisted_before_report_period": 1,
        "fund_type_not_equity_like": 1,
    }

    manifest = json.loads((tmp_path / "raw" / "20260630" / "fund_universe.json").read_text(encoding="utf-8"))
    assert {row["ts_code"] for row in manifest["excluded_funds"]} == {"000002.OF", "000004.OF"}
    assert manifest["batch_disclosed_additions"] == [
        {"previous_exclusion_reason": None, "ts_code": "000099.OF"}
    ]

    with duckdb.connect() as conn:
        coverage = conn.execute(
            f"""
            SELECT fund_share_code, coverage_status, universe_source, eligibility_reason,
                   universe_excluded_count, universe_exclusion_counts_json
            FROM read_parquet('{(tmp_path / 'coverage.parquet').as_posix()}')
            ORDER BY fund_share_code
            """
        ).fetchall()
    assert coverage == [
        (
            "000001.OF",
            "DISCLOSED_WITH_A_SHARE_ROWS",
            "fund_basic",
            "status_l_at_report_period",
            2,
            '{"delisted_before_report_period":1,"fund_type_not_equity_like":1}',
        ),
        (
            "000003.OF",
            "NOT_AVAILABLE",
            "fund_basic",
            "active_at_report_period",
            2,
            '{"delisted_before_report_period":1,"fund_type_not_equity_like":1}',
        ),
        (
            "000099.OF",
            "DISCLOSED_WITH_A_SHARE_ROWS",
            "batch_disclosed",
            "batch_disclosed_for_report_period",
            2,
            '{"delisted_before_report_period":1,"fund_type_not_equity_like":1}',
        ),
    ]


def test_missing_current_fund_basic_carries_forward_published_q2_metadata(
    tmp_path: Path, monkeypatch
) -> None:
    metadata_db = tmp_path / "published_q2.duckdb"
    with duckdb.connect(str(metadata_db)) as conn:
        conn.execute("CREATE SCHEMA staging")
        conn.execute(
            """
            CREATE TABLE staging.fund_disclosure_coverage_raw AS
            SELECT '000099.OF'::VARCHAR AS fund_share_code,
                   '稳定基金-A'::VARCHAR AS fund_name,
                   '稳定基金管理有限公司'::VARCHAR AS fund_company,
                   '混合型'::VARCHAR AS fund_type,
                   'L'::VARCHAR AS fund_status,
                   DATE '2020-01-01' AS found_date,
                   NULL::DATE AS due_date,
                   DATE '2020-01-02' AS list_date,
                   NULL::DATE AS delist_date,
                   '主动型'::VARCHAR AS invest_type,
                   'E'::VARCHAR AS fund_market
            """
        )

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        if payload["api_name"] == "fund_basic":
            rows = [_fund_basic_row("000001.OF", "当前基金", "股票型", "L")]
            return _Response(
                _payload(ingest.FUND_BASIC_FIELDS, rows if payload["params"]["market"] == "E" else [])
            )
        return _Response(
            _payload(
                ingest.PORTFOLIO_FIELDS,
                [
                    _portfolio_row("000001.OF", "600001.SH"),
                    _portfolio_row("000099.OF", "300099.SZ"),
                ],
            )
        )

    monkeypatch.setenv("TUSHARE_TOKEN", "test-secret")
    monkeypatch.setattr(ingest, "urlopen", fake_urlopen)

    result = _run(tmp_path, page_size=5000, metadata_db=metadata_db)

    assert result["published_metadata_fund_count"] == 1
    with duckdb.connect() as conn:
        snapshot = conn.execute(
            f"""
            SELECT fund_name, fund_company, fund_type
            FROM read_parquet('{(tmp_path / 'snapshot.parquet').as_posix()}')
            WHERE fund_share_code = '000099.OF'
            """
        ).fetchone()
        coverage = conn.execute(
            f"""
            SELECT fund_name, fund_company, fund_type, fund_status
            FROM read_parquet('{(tmp_path / 'coverage.parquet').as_posix()}')
            WHERE fund_share_code = '000099.OF'
            """
        ).fetchone()
    assert snapshot == ("稳定基金-A", "稳定基金管理有限公司", "混合型")
    assert coverage == ("稳定基金-A", "稳定基金管理有限公司", "混合型", "L")


def test_failed_later_batch_page_never_confirms_partial_fund(tmp_path: Path, monkeypatch) -> None:
    fund_rows = [
        _fund_basic_row("000001.OF", "跨页基金", "股票型", "L"),
        _fund_basic_row("000002.OF", "未出现基金", "混合型", "L"),
    ]

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        if payload["api_name"] == "fund_basic":
            rows = fund_rows if payload["params"]["market"] == "E" else []
            return _Response(_payload(ingest.FUND_BASIC_FIELDS, rows))
        params = payload["params"]
        assert "ts_code" not in params
        if params["offset"] == 0:
            return _Response(_payload(ingest.PORTFOLIO_FIELDS, [_portfolio_row("000001.OF", "600001.SH")]))
        if params["offset"] == 1:
            return _Response(_payload(ingest.PORTFOLIO_FIELDS, [_portfolio_row("000001.OF", "600002.SH")]))
        raise URLError("later page failed")

    monkeypatch.setenv("TUSHARE_TOKEN", "test-secret")
    monkeypatch.setattr(ingest, "urlopen", fake_urlopen)

    result = _run(tmp_path, fallback_mode="none", page_size=1)

    assert result["batch_pagination"] == "offset_failed_after_probe"
    assert result["batch_complete"] is False
    assert result["snapshot_rows"] == 0
    assert result["coverage"] == {"CALL_FAILED": 1, "NOT_AVAILABLE": 1}
    partial = ingest.TaskLedger(tmp_path / "ledger.jsonl").latest()["000001.OF"]
    assert partial["coverage_status"] == "CALL_FAILED"
    assert partial["request_state"] == "BATCH_INCOMPLETE_OFFSET_FAILED_AFTER_PROBE"
    assert partial["raw_json"]


def test_failed_batch_mode_refetches_seen_and_unseen_funds(tmp_path: Path, monkeypatch) -> None:
    fund_rows = [
        _fund_basic_row("000001.OF", "跨页基金", "股票型", "L"),
        _fund_basic_row("000002.OF", "未出现基金", "混合型", "L"),
    ]
    fallback_calls: list[str] = []

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        if payload["api_name"] == "fund_basic":
            rows = fund_rows if payload["params"]["market"] == "E" else []
            return _Response(_payload(ingest.FUND_BASIC_FIELDS, rows))
        params = payload["params"]
        if "ts_code" in params:
            fallback_calls.append(params["ts_code"])
            symbol = "600001.SH" if params["ts_code"] == "000001.OF" else "000002.SZ"
            return _Response(_payload(ingest.PORTFOLIO_FIELDS, [_portfolio_row(params["ts_code"], symbol)]))
        if params["offset"] == 0:
            return _Response(_payload(ingest.PORTFOLIO_FIELDS, [_portfolio_row("000001.OF", "600001.SH")]))
        if params["offset"] == 1:
            return _Response(_payload(ingest.PORTFOLIO_FIELDS, [_portfolio_row("000001.OF", "600002.SH")]))
        raise URLError("later page failed")

    monkeypatch.setenv("TUSHARE_TOKEN", "test-secret")
    monkeypatch.setattr(ingest, "urlopen", fake_urlopen)

    result = _run(tmp_path, fallback_mode="failed", page_size=1)

    assert result["batch_pagination"] == "offset_failed_after_probe"
    assert result["batch_complete"] is False
    assert result["fallback_requested"] == 2
    assert sorted(fallback_calls) == ["000001.OF", "000002.OF"]
    assert result["coverage"] == {"DISCLOSED_WITH_A_SHARE_ROWS": 2}
    assert result["snapshot_rows"] == 2
