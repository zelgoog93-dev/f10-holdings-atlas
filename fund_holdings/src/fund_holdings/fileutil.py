"""Shared file and JSON hashing helpers (refactor step 8a).

Centralizes the byte-identical sha256 implementations that were copied across
eight modules.  Three JSON canonicalization variants exist on purpose:

- ``canonical_json``: strict compact dump (institution ingest / crosscheck).
- ``canonical_json_lenient``: ``default=str`` coercion (V2.1 ingest).
- The RQData crosscheck additionally pre-processes values with its own
  recursive ``_json_safe`` before dumping; that coercion stays local there.

Do not "unify" these variants — the produced bytes are fingerprinted.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb

from .dbutil import quote_identifier, sql_literal


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_json_lenient(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


# --- Atomic writes (step 8g) ---
# Behaviors are parameterized, never "upgraded": pretty vs compact JSON, fsync
# on/off, and newline translation are all caller-declared because the produced
# bytes are fingerprinted.  newline=None keeps the platform translation (the
# legacy write_text variants, CRLF on Windows); newline="\n" preserves LF (the
# mkstemp/binary fsync variants).


def write_json_atomic(path: Path, payload: Any, *, pretty: bool, fsync: bool, newline: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    text = (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
        if pretty
        else json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    ) + "\n"
    try:
        if fsync:
            with temporary.open("w", encoding="utf-8", newline=newline if newline is not None else "\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        else:
            temporary.write_text(text, encoding="utf-8", newline=newline)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_text_atomic(path: Path, text: str, *, fsync: bool, encoding: str = "utf-8", newline: str | None = "\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        if fsync:
            with temporary.open("w", encoding=encoding, newline=newline) as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        else:
            temporary.write_text(text, encoding=encoding, newline=newline)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_bytes_atomic(path: Path, content: bytes) -> None:
    """Binary atomic write with fsync (the V2.1 ingest ledger variant)."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_parquet_atomic(
    path: Path,
    rows: Any,
    columns: Any,
    *,
    table_name: str,
    compression: str | None = None,
) -> None:
    """Atomic rows->parquet write via an in-memory DuckDB staging table.

    compression stays caller-declared: None keeps the DuckDB default (snappy,
    institution ingest/company tracking), "ZSTD" matches the RQData crosscheck —
    the encodings produce different bytes by design.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.stem}.{uuid4().hex}.tmp.parquet")
    column_names = [name for name, _ in columns]
    table_definition = ", ".join(f'"{name}" {data_type}' for name, data_type in columns)
    placeholders = ", ".join("?" for _ in column_names)
    compression_sql = f", COMPRESSION {compression}" if compression else ""
    try:
        with duckdb.connect(":memory:") as connection:
            connection.execute(f"CREATE TABLE {quote_identifier(table_name)} ({table_definition})")
            if rows:
                connection.executemany(
                    f"INSERT INTO {quote_identifier(table_name)} VALUES ({placeholders})",
                    [tuple(row.get(name) for name in column_names) for row in rows],
                )
            connection.execute(
                f"COPY {quote_identifier(table_name)} TO {sql_literal(temporary)} (FORMAT PARQUET{compression_sql})"
            )
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
