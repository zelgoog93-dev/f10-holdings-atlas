from __future__ import annotations

import json
from pathlib import Path

import duckdb

from fund_holdings import fileutil, institution_ingest


_FIELDS = [
    "ts_code",
    "ann_date",
    "end_date",
    "holder_name",
    "hold_amount",
    "hold_ratio",
    "hold_float_ratio",
    "hold_change",
    "holder_type",
    "ann_version",
]


def _write_complete_ledger(
    root: Path,
    *,
    endpoint: str,
    stock_code: str,
    items: list[list[object]],
) -> None:
    period = "20230331"
    safe_stock = stock_code.replace(".", "_")
    raw_relative = f"raw/{endpoint}/{period}/{safe_stock}/page_000000.json"
    response = {"code": 0, "data": {"fields": _FIELDS, "items": items}}
    response_hash = fileutil.sha256_json(response)
    raw = {
        "schema_version": institution_ingest.RAW_SCHEMA_VERSION,
        "kind": institution_ingest.RAW_KIND,
        "endpoint": endpoint,
        "requested_stock_code": stock_code,
        "requested_period": period,
        "pagination": {"page_complete": True, "terminal": True},
        "fetched_at_utc": "2026-07-20T00:00:00Z",
        "response_sha256": response_hash,
        "provider_response": response,
    }
    raw_path = root / raw_relative
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(json.dumps(raw, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    ledger = {
        "schema_version": institution_ingest.RAW_SCHEMA_VERSION,
        "kind": institution_ingest.LEDGER_KIND,
        "endpoint": endpoint,
        "stock_code": stock_code,
        "requested_period": period,
        "status": "COMPLETE",
        "pagination_complete": True,
        "raw_row_count": len(items),
        "provider_returned_periods": [period],
        "pages": [
            {
                "raw_path": raw_relative,
                "raw_file_sha256": fileutil.sha256_file(raw_path),
                "response_sha256": response_hash,
                "row_count": len(items),
            }
        ],
    }
    ledger_path = root / "ledger" / endpoint / period / f"{safe_stock}.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def test_streaming_normalization_bounds_rows_across_many_ledgers(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """The metric is a deterministic guard against total-input row retention."""

    batch_rows = 7
    ledger_rows = 16
    ledgers_per_endpoint = 48
    monkeypatch.setattr(institution_ingest, "_PARQUET_WRITE_BATCH_ROWS", batch_rows)
    raw_root = tmp_path / "raw"
    for endpoint in institution_ingest.ENDPOINTS:
        for index in range(ledgers_per_endpoint):
            stock_code = f"{600000 + index:06d}.SH"
            items = [
                [
                    stock_code,
                    "20230428",
                    "20230331",
                    "全国社保基金一一四组合",
                    1_000 + row_index,
                    1.0,
                    1.0,
                    0,
                    "C",
                    str(row_index),
                ]
                for row_index in range(ledger_rows)
            ]
            _write_complete_ledger(
                raw_root,
                endpoint=endpoint,
                stock_code=stock_code,
                items=items,
            )

    output = tmp_path / "normalized"
    manifest = institution_ingest.normalize_institution_holder_raw(raw_root, output)

    metrics = manifest["streaming_metrics"]
    assert metrics["writer_batch_rows"] == batch_rows
    assert metrics["max_ledger_rows_in_memory"] == ledger_rows
    assert metrics["peak_buffered_rows"] <= batch_rows * metrics["output_sink_count"]
    assert metrics["peak_buffered_rows"] < ledger_rows * ledgers_per_endpoint
    with duckdb.connect(":memory:") as connection:
        observed = connection.execute(
            """
            SELECT count(*)
            FROM read_parquet(?)
            UNION ALL
            SELECT count(*)
            FROM read_parquet(?)
            """,
            [
                str(output / "canonical" / "top10_holders.parquet"),
                str(output / "canonical" / "top10_floatholders.parquet"),
            ],
        ).fetchall()
    assert sum(row[0] for row in observed) == ledgers_per_endpoint * 2
