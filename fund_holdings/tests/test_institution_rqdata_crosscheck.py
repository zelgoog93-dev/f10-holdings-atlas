from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import pytest

from fund_holdings.institution_rqdata_crosscheck import (
    FORMAL_PERIODS,
    _LiveRqdataProvider,
    run_rqdata_main_shareholder_crosscheck,
)


class FakeRqdataProvider:
    def __init__(
        self,
        *,
        mode: str = "records",
        info_date: str = "2026-03-31",
        returned_end_date: str = "2026-03-31",
    ) -> None:
        self.mode = mode
        self.info_date = info_date
        self.returned_end_date = returned_end_date
        self.calls: list[dict[str, object]] = []

    def get_main_shareholder(
        self,
        order_book_ids: str | list[str],
        *,
        start_date: str,
        end_date: str,
        is_total: bool,
        market: str = "cn",
    ) -> list[dict[str, object]]:
        codes = [order_book_ids] if isinstance(order_book_ids, str) else list(order_book_ids)
        self.calls.append(
            {
                "order_book_ids": codes,
                "start_date": start_date,
                "end_date": end_date,
                "is_total": is_total,
                "market": market,
            }
        )
        if self.mode == "permission":
            raise RuntimeError("PermissionDenied: main shareholder is not entitled")
        if self.mode == "empty":
            return []
        return [
            {
                "order_book_id": code,
                "info_date": self.info_date,
                "end_date": self.returned_end_date,
                "rank": position,
                "shareholder_name": f"holder-{code}",
                "shareholder_attr": "企业",
                "shareholder_kind": "金融机构",
                "shareholder_type": "保险投资组合",
                "hold_percent_total": 1.5 if is_total else None,
                "hold_percent_float": 2.5,
                "share_pledge": 0.0,
                "share_freeze": 0.0,
                "unpublished_provider_field": {"preserve": code},
            }
            for position, code in enumerate(codes, start=1)
        ]


def _coverage_rows(output_dir: Path) -> list[tuple]:
    database = duckdb.connect(":memory:")
    try:
        return database.execute(
            "SELECT disclosure_scope, scope_is_total, status, record_count, "
            "canonical_truth, absence_inference_allowed, error_category "
            "FROM read_parquet(?) ORDER BY disclosure_scope, batch_key",
            [str(output_dir / "rqdata_main_shareholder_coverage.parquet")],
        ).fetchall()
    finally:
        database.close()


def test_batches_both_scopes_and_explicit_date_bounds(tmp_path: Path) -> None:
    provider = FakeRqdataProvider()
    manifest = run_rqdata_main_shareholder_crosscheck(
        ["000001.XSHE", "600000.XSHG", "300001.SZ"],
        tmp_path,
        provider,
        batch_size=2,
    )

    assert len(provider.calls) == 4
    assert {call["is_total"] for call in provider.calls} == {True, False}
    assert {call["start_date"] for call in provider.calls} == {"2022-10-01"}
    assert {call["end_date"] for call in provider.calls} == {"2026-03-31"}
    assert {call["market"] for call in provider.calls} == {"cn"}
    assert manifest["formal_report_periods"] == list(FORMAL_PERIODS)
    assert manifest["status"] == "COMPLETE"

    rows = _coverage_rows(tmp_path)
    assert len(rows) == 4
    assert all(row[4] is False and row[5] is False for row in rows)
    assert {row[0] for row in rows} == {"TOTAL_A_SHARE", "FLOATING_A_SHARE"}
    assert {row[1] for row in rows} == {True, False}


def test_total_and_float_scopes_are_stored_in_distinct_parquet_files(tmp_path: Path) -> None:
    provider = FakeRqdataProvider()
    run_rqdata_main_shareholder_crosscheck(["000001.XSHE"], tmp_path, provider)

    database = duckdb.connect(":memory:")
    try:
        total = database.execute(
            "SELECT disclosure_scope, scope_is_total, hold_percent_total FROM read_parquet(?)",
            [str(tmp_path / "rqdata_main_shareholder_total_a_share.parquet")],
        ).fetchone()
        floating = database.execute(
            "SELECT disclosure_scope, scope_is_total, hold_percent_total FROM read_parquet(?)",
            [str(tmp_path / "rqdata_main_shareholder_floating_a_share.parquet")],
        ).fetchone()
    finally:
        database.close()

    assert total == ("TOTAL_A_SHARE", True, 1.5)
    assert floating == ("FLOATING_A_SHARE", False, None)


def test_verified_resume_skips_provider_and_bad_hash_is_refetched(tmp_path: Path) -> None:
    provider = FakeRqdataProvider()
    run_rqdata_main_shareholder_crosscheck(["000001.XSHE", "600000.XSHG"], tmp_path, provider, batch_size=2)
    assert len(provider.calls) == 2

    run_rqdata_main_shareholder_crosscheck(["000001.XSHE", "600000.XSHG"], tmp_path, provider, batch_size=2)
    assert len(provider.calls) == 2

    raw_path = next((tmp_path / "raw").rglob("*.json"))
    raw_path.write_text('{"tampered":true}', encoding="utf-8")
    run_rqdata_main_shareholder_crosscheck(["000001.XSHE", "600000.XSHG"], tmp_path, provider, batch_size=2)
    assert len(provider.calls) == 3
    repaired = json.loads(raw_path.read_text(encoding="utf-8"))
    assert repaired["records_sha256"]
    assert repaired["resume_problem"] == "INVALID_RAW_SCHEMA"


def test_empty_response_is_indeterminate_and_never_an_absence_inference(tmp_path: Path) -> None:
    provider = FakeRqdataProvider(mode="empty")
    manifest = run_rqdata_main_shareholder_crosscheck(["000001.XSHE"], tmp_path, provider)

    assert manifest["status"] == "COMPLETE"
    assert manifest["absence_inference_allowed"] is False
    assert manifest["economic_exit_inference_allowed"] is False
    rows = _coverage_rows(tmp_path)
    assert all("EMPTY_PROVIDER_RESPONSE" in row[2] for row in rows)
    assert all(row[3] == 0 and row[4] is False and row[5] is False for row in rows)


def test_permission_denied_is_limited_coverage_not_canonical_truth(tmp_path: Path) -> None:
    provider = FakeRqdataProvider(mode="permission")
    manifest = run_rqdata_main_shareholder_crosscheck(["000001.XSHE"], tmp_path, provider)

    assert manifest["status"] == "COMPLETE_WITH_LIMITATIONS"
    rows = _coverage_rows(tmp_path)
    assert all("PERMISSION_DENIED" in row[2] for row in rows)
    assert all(row[6] == "PERMISSION_DENIED" for row in rows)
    assert all(row[4] is False and row[5] is False for row in rows)


def test_provider_fields_are_preserved_without_undocumented_amount_inference(tmp_path: Path) -> None:
    provider = FakeRqdataProvider()
    run_rqdata_main_shareholder_crosscheck(["000001.XSHE"], tmp_path, provider)

    database = duckdb.connect(":memory:")
    try:
        encoded = database.execute(
            "SELECT provider_row_json, report_period_in_formal_grid, stock_code "
            "FROM read_parquet(?)",
            [str(tmp_path / "rqdata_main_shareholder_total_a_share.parquet")],
        ).fetchone()
        columns = [
            row[0]
            for row in database.execute(
                "DESCRIBE SELECT * FROM read_parquet(?)",
                [str(tmp_path / "rqdata_main_shareholder_total_a_share.parquet")],
            ).fetchall()
        ]
    finally:
        database.close()

    assert json.loads(encoded[0])["unpublished_provider_field"] == {"preserve": "000001.XSHE"}
    assert encoded[1:] == ("2026-03-31", "000001")
    assert "hold_amount" not in columns


def test_end_date_after_formal_scope_is_rejected_before_provider_call(tmp_path: Path) -> None:
    provider = FakeRqdataProvider()

    with pytest.raises(ValueError, match="formal scope maximum 2026-03-31"):
        run_rqdata_main_shareholder_crosscheck(
            ["000001.XSHE"],
            tmp_path,
            provider,
            end_date="2026-06-30",
        )

    assert provider.calls == []
    assert list(tmp_path.iterdir()) == []


def test_bj_identifier_is_explicit_unsupported_coverage_and_never_sent(tmp_path: Path) -> None:
    provider = FakeRqdataProvider()
    manifest = run_rqdata_main_shareholder_crosscheck(
        ["000001.XSHE", "430047.BJ"],
        tmp_path,
        provider,
    )

    assert all("430047.BJ" not in call["order_book_ids"] for call in provider.calls)
    assert manifest["unsupported_order_book_ids"] == ["430047.BJ"]
    assert manifest["requested_order_book_count"] == 2
    assert manifest["submitted_order_book_count"] == 1
    assert manifest["status"] == "COMPLETE_WITH_LIMITATIONS"
    rows = _coverage_rows(tmp_path)
    unsupported = [row for row in rows if row[0] == "UNSUPPORTED_ORDER_BOOK_ID"]
    assert unsupported == [
        (
            "UNSUPPORTED_ORDER_BOOK_ID",
            None,
            "UNSUPPORTED_ORDER_BOOK_ID",
            0,
            False,
            False,
            "UNSUPPORTED_ORDER_BOOK_ID",
        )
    ]


def test_out_of_grid_returned_report_period_is_quarantined(tmp_path: Path) -> None:
    provider = FakeRqdataProvider(returned_end_date="2026-06-30")
    manifest = run_rqdata_main_shareholder_crosscheck(["000001.XSHE"], tmp_path, provider)

    assert manifest["status"] == "COMPLETE_WITH_LIMITATIONS"
    assert manifest["quarantine_file"]["row_count"] == 2
    database = duckdb.connect(":memory:")
    try:
        reasons = database.execute(
            "SELECT DISTINCT quarantine_reason FROM read_parquet(?)",
            [str(tmp_path / "rqdata_main_shareholder_quarantine.parquet")],
        ).fetchall()
        accepted_count = database.execute(
            "SELECT count(*) FROM read_parquet(?)",
            [str(tmp_path / "rqdata_main_shareholder_total_a_share.parquet")],
        ).fetchone()[0]
    finally:
        database.close()

    assert reasons == [("returned_report_period_outside_formal_grid",)]
    assert accepted_count == 0


def test_live_provider_passes_license_to_init_without_leaking_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "test-only-rqdata-license-never-log"

    class FakeRqdatacModule:
        def __init__(self) -> None:
            self.init_args: tuple[str, str] | None = None
            self.info_called = False

        def init(self, username: str, password: str) -> None:
            self.init_args = (username, password)
            print(password)
            print(password, file=sys.stderr)

        def info(self) -> None:
            self.info_called = True

        def get_main_shareholder(self, order_book_ids, **kwargs):
            return FakeRqdataProvider().get_main_shareholder(order_book_ids, **kwargs)

    fake_module = FakeRqdatacModule()
    monkeypatch.setenv("RQDATA_LICENSE", secret)
    argv_before = list(sys.argv)
    provider = _LiveRqdataProvider(rqdatac_module=fake_module)
    manifest = run_rqdata_main_shareholder_crosscheck(["000001.XSHE"], tmp_path, provider)
    captured = capsys.readouterr()

    assert fake_module.init_args == ("license", secret)
    assert fake_module.info_called is False
    assert captured.out == ""
    assert captured.err == ""
    assert sys.argv == argv_before
    assert secret not in "\n".join(sys.argv)
    assert secret not in json.dumps(manifest, ensure_ascii=False)
    for json_path in tmp_path.rglob("*.json"):
        assert secret not in json_path.read_text(encoding="utf-8")


def test_live_provider_redacts_license_from_initialization_exception(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "test-only-rqdata-license-in-provider-error"

    class FailingRqdatacModule:
        @staticmethod
        def init(username: str, password: str) -> None:
            print(password)
            print(password, file=sys.stderr)
            raise RuntimeError(f"provider rejected {password}")

    monkeypatch.setenv("RQDATA_LICENSE", secret)
    with pytest.raises(RuntimeError) as error:
        _LiveRqdataProvider(rqdatac_module=FailingRqdatacModule())
    captured = capsys.readouterr()

    assert secret not in str(error.value)
    assert captured.out == ""
    assert captured.err == ""
