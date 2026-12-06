"""Shared query-layer primitives for the V2.1 and V2.2 query modules (step 8h).

Deliberately NOT unified here: stock_code rules, period defaulting, release
verification, and the two quality-filter vocabularies — those stay per-module
because their semantics differ by design.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping


class QueryErrorBase(RuntimeError):
    """Shared base for query-layer errors; HTTP-mapped via status_code/code.

    Each module keeps its own hierarchy and verbatim error codes — this base
    only carries the shared shape.
    """

    status_code = 500
    code = "query_error"


@contextmanager
def open_readonly_connection(
    database_path: Any,
    *,
    error_cls: type[Exception],
    missing_message: str,
    connect_message: str,
    import_message: str | None = None,
) -> Iterator[Any]:
    """Open exactly one read-only DuckDB connection with per-side error wording."""

    if not database_path.is_file():
        raise error_cls(missing_message)
    try:
        import duckdb
    except ModuleNotFoundError as exc:  # pragma: no cover - dependency boundary
        raise error_cls(import_message or connect_message) from exc
    try:
        connection = duckdb.connect(str(database_path), read_only=True)
    except Exception as exc:
        raise error_cls(connect_message) from exc
    try:
        yield connection
    finally:
        connection.close()


def serialize_value(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, list):
        return [serialize_value(item) for item in value]
    if isinstance(value, tuple):
        return [serialize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): serialize_value(item) for key, item in value.items()}
    return value


def fetch_dicts(connection: Any, sql: str, params: Any) -> list[dict[str, Any]]:
    cursor = connection.execute(sql, params)
    names = [str(column[0]) for column in cursor.description]
    return [{name: serialize_value(value) for name, value in zip(names, row, strict=True)} for row in cursor.fetchall()]


def config_value(config: Any, name: str) -> Any:
    if isinstance(config, Mapping):
        return config.get(name)
    return getattr(config, name, None)


def concept_contains_sql(column_sql: str) -> str:
    return (
        "list_contains("
        f"list_transform(string_split(COALESCE(CAST({column_sql} AS VARCHAR), ''), ';'), "
        "lambda concept_value: TRIM(concept_value)), ?)"
    )


def minimum_count(value: Any, *, error_cls: type[Exception], name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 1_000_000:
        raise error_cls(f"{name} must be an integer between 0 and 1000000")
    return value


def make_text_validator(error_cls: type[Exception], *, default_max_length: int):
    """Build the module-local text validator with its own error class and default cap."""

    def _validate(name: str, value: Any, *, required: bool = False, max_length: int = default_max_length) -> str | None:
        if value is None:
            if required:
                raise error_cls(f"{name} is required")
            return None
        if not isinstance(value, str):
            raise error_cls(f"{name} must be text")
        normalized = value.strip()
        if not normalized or len(normalized) > max_length or any(ord(char) < 32 for char in normalized):
            raise error_cls(f"{name} must be non-empty text no longer than {max_length} characters")
        return normalized

    return _validate


# --- Batch 2: parameterized resolution helpers ---


def resolve_page(
    page: Any,
    page_size: Any,
    *,
    cap: int,
    validation_error: type[Exception],
    data_error: type[Exception],
) -> tuple[int, int]:
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
        raise data_error("api_max_page_size must be a positive integer")
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise validation_error("page must be a positive integer")
    if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= cap:
        raise validation_error(f"page_size must be an integer between 1 and {cap}")
    return page, page_size


def resolve_database_path(
    config: Any,
    *,
    keys: tuple[str, ...],
    error_cls: type[Exception],
    missing_message: str,
    schema_validator: Any = None,
) -> Any:
    value = None
    for key in keys:
        value = config_value(config, key)
        if value is not None:
            break
    if value is None:
        raise error_cls(missing_message)
    if schema_validator is not None:
        schema_validator(config)
    from pathlib import Path

    return Path(value).expanduser().resolve()


def parse_period_value(value: Any, *, error_cls: type[Exception], message: str = "period must be an ISO date or YYYYQn label") -> Any:
    """Parse a YYYYQn label or ISO date; returns None for empty input.

    Only the parsing is shared — each module keeps its own default-period and
    allowed-set policy, and its own error wording.
    """

    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, str):
        quarter = re.fullmatch(r"\s*(\d{4})[Qq]([1-4])\s*", value)
        if quarter:
            year, quarter_number = int(quarter.group(1)), int(quarter.group(2))
            month_day = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}[quarter_number]
            value = date(year, *month_day)
        else:
            try:
                value = date.fromisoformat(value)
            except ValueError as exc:
                raise error_cls(message) from exc
    if not isinstance(value, date):
        raise error_cls(message)
    return value
