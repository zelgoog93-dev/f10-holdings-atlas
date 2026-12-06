"""Company-side Q2 tracking fetches, isolated from the holdings warehouse."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen
from uuid import uuid4

import duckdb

from .holder_names import normalize_holder_name as _canonical_normalize_holder_name


TUSHARE_API_URL = "https://api.tushare.pro"
DEFAULT_TOKEN_ENV = "TUSHARE_TOKEN"
QUALITY_LEDGER_NAME = "company_tracking_quality_ledger.json"

HttpPost = Callable[[str, Mapping[str, Any], float], Mapping[str, Any]]
Sleep = Callable[[float], None]
Monotonic = Callable[[], float]

_ENDPOINT_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "top10_holders": (
        ("ts_code", "VARCHAR"),
        ("ann_date", "VARCHAR"),
        ("end_date", "VARCHAR"),
        ("holder_name", "VARCHAR"),
        ("holder_name_normalized", "VARCHAR"),
        ("hold_amount", "DOUBLE"),
        ("hold_ratio", "DOUBLE"),
        ("hold_float_ratio", "DOUBLE"),
        ("hold_change", "DOUBLE"),
        ("holder_type", "VARCHAR"),
        ("source_endpoint", "VARCHAR"),
        ("query_period", "VARCHAR"),
        ("fetched_at_utc", "VARCHAR"),
    ),
    "top10_floatholders": (
        ("ts_code", "VARCHAR"),
        ("ann_date", "VARCHAR"),
        ("end_date", "VARCHAR"),
        ("holder_name", "VARCHAR"),
        ("holder_name_normalized", "VARCHAR"),
        ("hold_amount", "DOUBLE"),
        ("hold_ratio", "DOUBLE"),
        ("hold_float_ratio", "DOUBLE"),
        ("hold_change", "DOUBLE"),
        ("holder_type", "VARCHAR"),
        ("source_endpoint", "VARCHAR"),
        ("query_period", "VARCHAR"),
        ("fetched_at_utc", "VARCHAR"),
    ),
    "stk_holdernumber": (
        ("ts_code", "VARCHAR"),
        ("ann_date", "VARCHAR"),
        ("end_date", "VARCHAR"),
        ("holder_num", "BIGINT"),
        ("source_endpoint", "VARCHAR"),
        ("query_period", "VARCHAR"),
        ("fetched_at_utc", "VARCHAR"),
    ),
    "stk_holdertrade": (
        ("ts_code", "VARCHAR"),
        ("ann_date", "VARCHAR"),
        ("holder_name", "VARCHAR"),
        ("holder_name_normalized", "VARCHAR"),
        ("holder_type", "VARCHAR"),
        ("in_de", "VARCHAR"),
        ("change_vol", "DOUBLE"),
        ("change_ratio", "DOUBLE"),
        ("after_share", "DOUBLE"),
        ("after_ratio", "DOUBLE"),
        ("avg_price", "DOUBLE"),
        ("total_share", "DOUBLE"),
        ("begin_date", "VARCHAR"),
        ("close_date", "VARCHAR"),
        ("source_endpoint", "VARCHAR"),
        ("query_period", "VARCHAR"),
        ("fetched_at_utc", "VARCHAR"),
    ),
}

_ENDPOINT_KEYS: dict[str, tuple[str, ...]] = {
    "top10_holders": ("ts_code", "ann_date", "end_date", "holder_name", "holder_type"),
    "top10_floatholders": ("ts_code", "ann_date", "end_date", "holder_name", "holder_type"),
    "stk_holdernumber": ("ts_code", "ann_date", "end_date"),
    "stk_holdertrade": (
        "ts_code",
        "ann_date",
        "holder_name",
        "holder_type",
        "in_de",
        "begin_date",
        "close_date",
        "change_vol",
        "change_ratio",
        "after_share",
        "after_ratio",
        "avg_price",
        "total_share",
    ),
}


class TushareApiError(RuntimeError):
    """A transport or provider response failure that is safe to retry."""


class _RequestStartLimiter:
    def __init__(self, min_interval_seconds: float, sleep_fn: Sleep, monotonic_fn: Monotonic) -> None:
        self._min_interval_seconds = min_interval_seconds
        self._sleep_fn = sleep_fn
        self._monotonic_fn = monotonic_fn
        self._last_started: float | None = None

    def wait(self) -> None:
        now = self._monotonic_fn()
        if self._last_started is not None:
            scheduled = self._last_started + self._min_interval_seconds
            if now < scheduled:
                self._sleep_fn(scheduled - now)
                now = max(scheduled, self._monotonic_fn())
        self._last_started = now


def fetch_company_tracking(
    output_dir: str | Path,
    stock_universe: Iterable[str],
    period: str | date = "20260630",
    *,
    max_universe: int = 500,
    trade_start_date: str | date | None = None,
    trade_end_date: str | date | None = None,
    refresh: bool = False,
    token_env: str = DEFAULT_TOKEN_ENV,
    api_url: str = TUSHARE_API_URL,
    max_attempts: int = 3,
    page_size: int = 3000,
    max_pages: int = 100,
    min_interval_seconds: float = 0.3,
    retry_backoff_seconds: float = 0.25,
    timeout_seconds: float = 30.0,
    http_post: HttpPost | None = None,
    sleep_fn: Sleep = time.sleep,
    monotonic_fn: Monotonic = time.monotonic,
) -> dict[str, Any]:
    """Fetch bounded company-side evidence and produce raw JSON plus Parquet.

    ``stk_holdertrade`` only exposes disclosed material-holder events.  An
    empty response is therefore stored as an indeterminate provider response,
    never as a conclusion that no holder trading occurred.  The function never
    opens or writes a DuckDB database; its in-memory DuckDB connection is used
    solely to encode the requested normalized Parquet artifacts.
    """

    if max_universe < 1:
        raise ValueError("max_universe must be at least 1")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    _validate_pagination(page_size, max_pages)
    if min_interval_seconds < 0:
        raise ValueError("min_interval_seconds must be non-negative")
    if retry_backoff_seconds < 0:
        raise ValueError("retry_backoff_seconds must be non-negative")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    report_period = _yyyymmdd(period, "period")
    codes = _bounded_stock_codes(stock_universe, max_universe)
    default_start = _quarter_start(report_period)
    trade_start = _yyyymmdd(trade_start_date or default_start, "trade_start_date")
    trade_end = _yyyymmdd(trade_end_date or report_period, "trade_end_date")
    if trade_start > trade_end:
        raise ValueError("trade_start_date must not be after trade_end_date")

    token = _token_from_environment(token_env)
    root = Path(output_dir).expanduser().resolve()
    raw_root = root / "raw" / report_period
    normalized_root = root / "normalized" / report_period
    ledger_path = root / QUALITY_LEDGER_NAME
    ledger = _load_ledger(ledger_path)
    prior_stocks = ledger.get("stocks", {})
    ledger["stocks"] = {stock_code: prior_stocks.get(stock_code, {}) for stock_code in codes}
    post = http_post or _default_http_post
    limiter = _RequestStartLimiter(min_interval_seconds, sleep_fn, monotonic_fn)
    normalized: dict[str, list[dict[str, Any]]] = {endpoint: [] for endpoint in _ENDPOINT_COLUMNS}
    failed: dict[str, dict[str, str]] = {}

    for stock_code in codes:
        stock_ledger = ledger.setdefault("stocks", {}).setdefault(stock_code, {})
        for endpoint, params in _endpoint_requests(stock_code, report_period, trade_start, trade_end):
            raw_path = raw_root / _safe_stock_code(stock_code) / f"{endpoint}.json"
            raw_payload = (
                None
                if refresh
                else _read_valid_raw(raw_path, endpoint, stock_code, report_period, params)
            )
            reused = raw_payload is not None
            try:
                if raw_payload is None:
                    fields, items, pagination = _request_payload(
                        api_name=endpoint,
                        token=token,
                        params=params,
                        api_url=api_url,
                        max_attempts=max_attempts,
                        retry_backoff_seconds=retry_backoff_seconds,
                        timeout_seconds=timeout_seconds,
                        http_post=post,
                        sleep_fn=sleep_fn,
                        limiter=limiter,
                        page_size=page_size,
                        max_pages=max_pages,
                        reference_rows=(
                            [
                                row
                                for row in normalized["top10_holders"]
                                if row.get("ts_code") == stock_code
                                and row.get("ann_date") is not None
                                and row.get("end_date") == report_period
                            ]
                            if endpoint == "top10_floatholders"
                            else None
                        ),
                    )
                    raw_payload = {
                        "schema_version": 2,
                        "endpoint": endpoint,
                        "stock_code": stock_code,
                        "period": report_period,
                        "params": params,
                        "fetched_at_utc": _utc_now(),
                        "pagination": pagination,
                        "response": {"fields": fields, "items": items},
                    }
                    _write_json_atomic(raw_path, raw_payload)
                rows = _normalized_rows(endpoint, raw_payload)
                normalized[endpoint].extend(rows)
                stock_ledger[endpoint] = _endpoint_ledger_entry(
                    raw_path,
                    endpoint=endpoint,
                    row_count=len(rows),
                    pagination=raw_payload.get("pagination"),
                    status=(
                        "reused_empty_response"
                        if reused and not rows
                        else ("reused_valid_raw" if reused else ("empty_response" if not rows else "fetched"))
                    ),
                )
            except Exception as exc:  # Preserve other stock/endpoint evidence for a resume run.
                stock_ledger[endpoint] = {
                    "status": "failed",
                    "updated_at_utc": _utc_now(),
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:500],
                }
                failed.setdefault(stock_code, {})[endpoint] = f"{type(exc).__name__}: {exc}"

    normalized_files: dict[str, dict[str, Any]] = {}
    for endpoint, rows in normalized.items():
        path = normalized_root / f"{endpoint}.parquet"
        _write_parquet_atomic(path, _ENDPOINT_COLUMNS[endpoint], rows)
        normalized_files[endpoint] = {
            "path": str(path.relative_to(root)),
            "sha256": _sha256(path),
            "row_count": len(rows),
        }

    ledger.update(
        {
            "schema_version": 2,
            "kind": "tushare_company_tracking",
            "period": report_period,
            "stock_universe": codes,
            "holder_trade_window": {"start_date": trade_start, "end_date": trade_end},
            "page_size": page_size,
            "max_pages": max_pages,
            "min_interval_seconds": min_interval_seconds,
            "normalized_files": normalized_files,
            "quality_status": "complete" if not failed else "partial",
            "updated_at_utc": _utc_now(),
        }
    )
    _write_json_atomic(ledger_path, ledger)
    return {
        "output_dir": str(root),
        "ledger_path": str(ledger_path),
        "period": report_period,
        "stock_universe": codes,
        "normalized_files": {endpoint: str(normalized_root / f"{endpoint}.parquet") for endpoint in normalized},
        "failed": failed,
        "complete": not failed,
    }


def refresh_company_tracking(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Alias matching the market-cache refresh verb."""

    return fetch_company_tracking(*args, **kwargs)


def normalize_holder_name(value: str | None) -> str | None:
    """Canonical comparison key (P1-5) without mutating the provider name."""

    if value is None:
        return None
    return _canonical_normalize_holder_name(value) or None


def _endpoint_requests(
    stock_code: str, report_period: str, trade_start: str, trade_end: str
) -> tuple[tuple[str, dict[str, str]], ...]:
    return (
        ("top10_holders", {"ts_code": stock_code, "period": report_period}),
        ("top10_floatholders", {"ts_code": stock_code, "period": report_period}),
        ("stk_holdernumber", {"ts_code": stock_code, "enddate": report_period}),
        ("stk_holdertrade", {"ts_code": stock_code, "start_date": trade_start, "end_date": trade_end}),
    )


def _request_payload(
    *,
    api_name: str,
    token: str,
    params: Mapping[str, str],
    api_url: str,
    max_attempts: int,
    retry_backoff_seconds: float,
    timeout_seconds: float,
    http_post: HttpPost,
    sleep_fn: Sleep,
    limiter: _RequestStartLimiter,
    page_size: int,
    max_pages: int,
    reference_rows: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[str], list[Any], dict[str, Any]]:
    all_items: list[Any] = []
    page_hashes: list[str] = []
    expected_fields: list[str] | None = None
    terminal_page_row_count = 0
    for page_index in range(max_pages):
        offset = page_index * page_size
        page_params = {**params, "limit": page_size, "offset": offset}
        fields, items, page_hash = _request_page(
            api_name=api_name,
            token=token,
            params=page_params,
            api_url=api_url,
            max_attempts=max_attempts,
            retry_backoff_seconds=retry_backoff_seconds,
            timeout_seconds=timeout_seconds,
            http_post=http_post,
            sleep_fn=sleep_fn,
            limiter=limiter,
        )
        if len(items) > page_size:
            raise TushareApiError(f"{api_name} returned more than limit={page_size} rows")
        if expected_fields is None:
            expected_fields = fields
        elif fields != expected_fields:
            raise TushareApiError(f"{api_name} response fields changed between pages")
        if page_hash in page_hashes:
            raise TushareApiError(f"{api_name} repeated a page at offset={offset}")
        page_hashes.append(page_hash)
        all_items.extend(items)
        terminal_page_row_count = len(items)
        if len(items) < page_size:
            break
    else:
        raise TushareApiError(
            f"{api_name} reached max_pages={max_pages} without a short terminal page"
        )

    assert expected_fields is not None
    raw_row_count = len(all_items)
    deduped_items, conflict_resolutions = _dedupe_items_after_fetch(
        api_name,
        expected_fields,
        all_items,
        reference_rows=reference_rows,
    )
    pagination: dict[str, Any] = {
        "complete": True,
        "page_size": page_size,
        "page_count": len(page_hashes),
        "page_hashes": page_hashes,
        "terminal_page_row_count": terminal_page_row_count,
        "raw_row_count": raw_row_count,
        "row_count": len(deduped_items),
    }
    if conflict_resolutions:
        pagination["conflict_resolution_count"] = len(conflict_resolutions)
        pagination["conflict_resolutions"] = conflict_resolutions
    return expected_fields, deduped_items, pagination


def _request_page(
    *,
    api_name: str,
    token: str,
    params: Mapping[str, Any],
    api_url: str,
    max_attempts: int,
    retry_backoff_seconds: float,
    timeout_seconds: float,
    http_post: HttpPost,
    sleep_fn: Sleep,
    limiter: _RequestStartLimiter,
) -> tuple[list[str], list[Any], str]:
    payload = {"api_name": api_name, "token": token, "params": dict(params)}
    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            limiter.wait()
            response = http_post(api_url, payload, timeout_seconds)
            code = response.get("code")
            if code not in (0, None):
                raise TushareApiError(f"{api_name} returned code {code}: {response.get('msg', '')}")
            data = response.get("data", {})
            if not isinstance(data, Mapping):
                raise TushareApiError(f"{api_name} response data is not an object")
            fields = data.get("fields", [])
            items = data.get("items", [])
            if not isinstance(fields, list) or not isinstance(items, list):
                raise TushareApiError(f"{api_name} response fields/items are invalid")
            field_names = [str(field) for field in fields]
            return field_names, items, _page_hash(field_names, items)
        except Exception as exc:
            last_error = exc
            if attempt == max_attempts:
                break
            delay = retry_backoff_seconds * (2 ** (attempt - 1))
            if delay:
                sleep_fn(delay)
    assert last_error is not None
    raise TushareApiError(f"{api_name} failed after {max_attempts} attempts: {last_error}") from last_error


def _dedupe_items_after_fetch(
    api_name: str,
    fields: Sequence[str],
    items: Sequence[Any],
    *,
    reference_rows: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[list[Any]], list[dict[str, Any]]]:
    rows = _rows_from_items(fields, items, api_name)
    key_columns = _ENDPOINT_KEYS[api_name]
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in rows:
        key = tuple(
            json.dumps(row.get(column), ensure_ascii=False, sort_keys=True, default=str)
            for column in key_columns
        )
        groups.setdefault(key, []).append(row)

    deduped: list[dict[str, Any]] = []
    conflict_resolutions: list[dict[str, Any]] = []
    for key, candidates in groups.items():
        first = candidates[0]
        if all(candidate == first for candidate in candidates[1:]):
            deduped.append(first)
            continue
        if api_name != "top10_floatholders":
            raise TushareApiError(f"{api_name} returned conflicting duplicate key {key!r}")
        resolved = _resolve_float_holder_conflict(candidates, reference_rows or ())
        if resolved is None:
            raise TushareApiError(f"{api_name} returned conflicting duplicate key {key!r}")
        selected, audit = resolved
        deduped.append(selected)
        conflict_resolutions.append(audit)
    return [[row.get(field) for field in fields] for row in deduped], conflict_resolutions


def _resolve_float_holder_conflict(
    candidates: Sequence[Mapping[str, Any]],
    reference_rows: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Resolve a provider conflict only when total-holder evidence is decisive."""

    if len(candidates) < 2:
        return None
    first = candidates[0]
    holder_name = normalize_holder_name(_text_or_none(first.get("holder_name")))
    matches = [
        row
        for row in reference_rows
        if row.get("ts_code") == first.get("ts_code")
        and row.get("ann_date") == first.get("ann_date")
        and row.get("end_date") == first.get("end_date")
        and row.get("holder_type") == first.get("holder_type")
        and normalize_holder_name(_text_or_none(row.get("holder_name"))) == holder_name
        and _as_float(row.get("hold_amount")) is not None
    ]
    reference_amounts = {_as_float(row.get("hold_amount")) for row in matches}
    if len(reference_amounts) != 1:
        return None
    total_hold_amount = next(iter(reference_amounts))
    assert total_hold_amount is not None

    amounts = [(dict(candidate), _as_float(candidate.get("hold_amount"))) for candidate in candidates]
    if any(amount is None for _, amount in amounts):
        return None
    exact_matches = [row for row, amount in amounts if abs(float(amount) - total_hold_amount) <= 0.5]
    if len(exact_matches) == 1:
        selected = exact_matches[0]
        reason = "exact_total_holder_amount_match"
    else:
        not_above_total = [row for row, amount in amounts if float(amount) <= total_hold_amount + 0.5]
        if len(not_above_total) != 1:
            return None
        selected = not_above_total[0]
        reason = "unique_float_amount_not_above_total_holder_amount"

    audit = {
        "key": {column: first.get(column) for column in _ENDPOINT_KEYS["top10_floatholders"]},
        "reason": reason,
        "reference_endpoint": "top10_holders",
        "reference_hold_amount": total_hold_amount,
        "candidate_rows": [dict(candidate) for candidate in candidates],
        "selected_row": selected,
    }
    return selected, audit


def _rows_from_items(
    fields: Sequence[str], items: Sequence[Any], api_name: str
) -> list[dict[str, Any]]:
    if len(set(fields)) != len(fields):
        raise TushareApiError(f"{api_name} response has duplicate field names")
    rows: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping):
            rows.append({str(key): value for key, value in item.items()})
        elif isinstance(item, list) and len(item) == len(fields):
            rows.append(dict(zip(fields, item, strict=True)))
        else:
            raise TushareApiError(f"{api_name} response item does not match fields")
    return rows


def _page_hash(fields: Sequence[str], items: Sequence[Any]) -> str:
    encoded = json.dumps(
        {"fields": list(fields), "items": list(items)},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalized_rows(endpoint: str, raw_payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    response = raw_payload.get("response")
    if not isinstance(response, Mapping):
        raise ValueError("raw payload is missing a response object")
    fields = response.get("fields")
    items = response.get("items")
    if not isinstance(fields, list) or not isinstance(items, list):
        raise ValueError("raw payload fields/items are invalid")
    field_names = [str(field) for field in fields]
    if len(set(field_names)) != len(field_names):
        raise ValueError("raw payload has duplicate response fields")

    rows: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping):
            source = {str(key): value for key, value in item.items()}
        elif isinstance(item, list) and len(item) == len(field_names):
            source = dict(zip(field_names, item, strict=True))
        else:
            raise ValueError("raw payload response item does not match fields")
        rows.append(_normalize_row(endpoint, source, raw_payload))
    return rows


def _normalize_row(endpoint: str, source: Mapping[str, Any], raw_payload: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for column, duckdb_type in _ENDPOINT_COLUMNS[endpoint]:
        if column in {"source_endpoint", "query_period", "fetched_at_utc", "holder_name_normalized"}:
            continue
        value = source.get(column)
        if duckdb_type == "DOUBLE":
            row[column] = _as_float(value)
        elif duckdb_type == "BIGINT":
            row[column] = _as_int(value)
        else:
            row[column] = _text_or_none(value)
    if "holder_name" in row:
        # Keep the provider string byte-for-byte as the exact comparison value.
        raw_name = source.get("holder_name")
        row["holder_name"] = raw_name if isinstance(raw_name, str) else _text_or_none(raw_name)
        row["holder_name_normalized"] = normalize_holder_name(row["holder_name"])
    row["source_endpoint"] = endpoint
    row["query_period"] = _text_or_none(raw_payload.get("period"))
    row["fetched_at_utc"] = _text_or_none(raw_payload.get("fetched_at_utc"))
    return row


def _read_valid_raw(
    path: Path,
    endpoint: str,
    stock_code: str,
    period: str,
    expected_params: Mapping[str, str],
) -> dict[str, Any] | None:
    if not path.is_file() or path.stat().st_size == 0:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("schema_version") != 2:
        return None
    if payload.get("endpoint") != endpoint or payload.get("stock_code") != stock_code or payload.get("period") != period:
        return None
    if payload.get("params") != dict(expected_params):
        return None
    response = payload.get("response")
    if not isinstance(response, dict) or not isinstance(response.get("fields"), list) or not isinstance(response.get("items"), list):
        return None
    pagination = payload.get("pagination")
    if not isinstance(pagination, dict) or pagination.get("complete") is not True:
        return None
    return payload


def _endpoint_ledger_entry(
    path: Path,
    *,
    endpoint: str,
    row_count: int,
    status: str,
    pagination: Any,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "status": status,
        "raw_file": str(path),
        "sha256": _sha256(path),
        "row_count": row_count,
        "updated_at_utc": _utc_now(),
    }
    if isinstance(pagination, Mapping):
        entry["pagination"] = dict(pagination)
    if row_count == 0:
        entry["absence_interpretation"] = (
            "empty_provider_response_not_evidence_of_no_holder_trading"
            if endpoint == "stk_holdertrade"
            else "empty_provider_response_not_evidence_of_no_company_side_change"
        )
    return entry


from .fileutil import write_parquet_atomic as _fu_write_parquet_atomic  # 8g: centralized in fileutil


def _write_parquet_atomic(
    path: Path, columns: Sequence[tuple[str, str]], rows: Sequence[Mapping[str, Any]]
) -> None:
    _fu_write_parquet_atomic(path, rows, columns, table_name="normalized", compression=None)


def _load_ledger(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": 2, "kind": "tushare_company_tracking", "stocks": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema_version": 2, "kind": "tushare_company_tracking", "stocks": {}}
    if not isinstance(payload, dict) or not isinstance(payload.get("stocks", {}), dict):
        return {"schema_version": 2, "kind": "tushare_company_tracking", "stocks": {}}
    return payload


from .fileutil import write_json_atomic as _fu_write_json_atomic  # 8g: centralized in fileutil


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    _fu_write_json_atomic(path, payload, pretty=True, fsync=False)


def _default_http_post(url: str, payload: Mapping[str, Any], timeout_seconds: float) -> Mapping[str, Any]:
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "fund-holdings-company-tracking/0.2"},
        method="POST",
    )
    with urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310 - fixed official endpoint by default
        decoded = json.loads(response.read().decode("utf-8"))
    if not isinstance(decoded, Mapping):
        raise TushareApiError("Tushare response is not a JSON object")
    return decoded


def _bounded_stock_codes(stock_universe: Iterable[str], max_universe: int) -> list[str]:
    codes: list[str] = []
    seen: set[str] = set()
    for item in stock_universe:
        code = str(item).strip().upper()
        if not re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", code):
            raise ValueError(f"invalid A-share stock code: {item!r}")
        if code not in seen:
            seen.add(code)
            codes.append(code)
    if not codes:
        raise ValueError("stock_universe must contain at least one stock code")
    if len(codes) > max_universe:
        raise ValueError(f"stock_universe has {len(codes)} codes, exceeding max_universe={max_universe}")
    return codes


def _quarter_start(period: str) -> str:
    parsed = datetime.strptime(period, "%Y%m%d").date()
    quarter_month = ((parsed.month - 1) // 3) * 3 + 1
    return date(parsed.year, quarter_month, 1).strftime("%Y%m%d")


def _token_from_environment(token_env: str) -> str:
    token = os.environ.get(token_env)
    if not token or not token.strip():
        raise RuntimeError(f"{token_env} is not set in this process")
    return token.strip()


def _validate_pagination(page_size: int, max_pages: int) -> None:
    if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 5000:
        raise ValueError("page_size must be an integer between 1 and 5000")
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
        raise ValueError("max_pages must be a positive integer")


def _yyyymmdd(value: str | date, field_name: str) -> str:
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a YYYYMMDD, YYYY-MM-DD, or date")
    normalized = value.replace("-", "")
    if not re.fullmatch(r"\d{8}", normalized):
        raise ValueError(f"{field_name} must be a YYYYMMDD, YYYY-MM-DD, or date")
    try:
        datetime.strptime(normalized, "%Y%m%d")
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a real calendar date") from exc
    return normalized


def _safe_stock_code(stock_code: str) -> str:
    return stock_code.replace(".", "_")


def _text_or_none(value: Any) -> str | None:
    return None if value is None else str(value)


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


from .fileutil import sha256_file as _sha256  # 8a: centralized in fileutil


from .dbutil import sql_literal as _sql_literal  # 8d: centralized in dbutil


from .timeutil import now_utc as _utc_now  # 8c: centralized in timeutil
