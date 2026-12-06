"""Step 8g contract tests: atomic write variants keep their distinct byte contracts."""

from __future__ import annotations

import json
import os

import duckdb
import pytest

from fund_holdings.fileutil import (
    write_bytes_atomic,
    write_json_atomic,
    write_parquet_atomic,
    write_text_atomic,
)

PAYLOAD = {"b": [1, 2], "a": {"x": "值"}}


def test_pretty_variant_is_indented_sorted_with_trailing_newline(tmp_path) -> None:
    target = tmp_path / "manifest.json"
    write_json_atomic(target, PAYLOAD, pretty=True, fsync=False)
    raw = target.read_bytes()
    assert raw == (json.dumps(PAYLOAD, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8").replace(
        b"\n", os.linesep.encode()
    )
    assert not list(tmp_path.glob("*.tmp"))


def test_compact_variant_has_no_whitespace(tmp_path) -> None:
    target = tmp_path / "page.json"
    write_json_atomic(target, PAYLOAD, pretty=False, fsync=False)
    with open(target, encoding="utf-8", newline="") as handle:
        text = handle.read()
    assert text == json.dumps(PAYLOAD, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + os.linesep


def test_fsync_variant_preserves_lf(tmp_path) -> None:
    target = tmp_path / "audit.json"
    write_json_atomic(target, PAYLOAD, pretty=True, fsync=True, newline="\n")
    raw = target.read_bytes()
    assert b"\r\n" not in raw
    assert raw.endswith(b"\n")


def test_text_and_bytes_atomic(tmp_path) -> None:
    text_target = tmp_path / "lines.txt"
    write_text_atomic(text_target, "a\nb\n", fsync=True, encoding="ascii", newline="\n")
    assert text_target.read_bytes() == b"a\nb\n"
    bytes_target = tmp_path / "ledger.ndjson"
    write_bytes_atomic(bytes_target, b'{"row": 1}\n')
    assert bytes_target.read_bytes() == b'{"row": 1}\n'


def test_write_text_atomic_no_fsync_default_newline_translates(tmp_path) -> None:
    target = tmp_path / "plain.txt"
    write_text_atomic(target, "x\ny\n", fsync=False, newline=None)
    assert target.read_bytes() == f"x{os.linesep}y{os.linesep}".encode("utf-8")


def _read_parquet(path):
    with duckdb.connect(":memory:") as connection:
        return connection.execute("SELECT * FROM read_parquet(?)", [str(path)]).fetchall()


def test_parquet_atomic_round_trip_and_empty(tmp_path) -> None:
    columns = [("stock_code", "VARCHAR"), ("weight", "DOUBLE")]
    rows = [{"stock_code": "600001.SH", "weight": 1.5}, {"stock_code": "600002.SH", "weight": None}]
    target = tmp_path / "out.parquet"
    write_parquet_atomic(target, rows, columns, table_name="normalized", compression=None)
    assert _read_parquet(target) == [("600001.SH", 1.5), ("600002.SH", None)]
    empty = tmp_path / "empty.parquet"
    write_parquet_atomic(empty, [], columns, table_name="normalized", compression=None)
    assert _read_parquet(empty) == []


def test_parquet_compression_parameter_produces_different_bytes(tmp_path) -> None:
    columns = [("stock_code", "VARCHAR")]
    rows = [{"stock_code": f"6000{i:02d}.SH"} for i in range(200)]
    snappy = tmp_path / "snappy.parquet"
    zstd = tmp_path / "zstd.parquet"
    write_parquet_atomic(snappy, rows, columns, table_name="normalized", compression=None)
    write_parquet_atomic(zstd, rows, columns, table_name="source", compression="ZSTD")
    assert snappy.read_bytes() != zstd.read_bytes()
    assert _read_parquet(snappy) == _read_parquet(zstd)
