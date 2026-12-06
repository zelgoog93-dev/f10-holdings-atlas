"""Incremental, resumable Tushare market-cache refreshes.

The builder consumes one ``market_YYYYMMDD.csv`` file per open SSE date and a
``trade_cal_*.csv`` calendar.  This module writes only those cache artifacts
and its JSON ledger; it does not open or modify a warehouse.
"""

from __future__ import annotations

import csv
import io
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen
from uuid import uuid4


TUSHARE_API_URL = "https://api.tushare.pro"
DEFAULT_TOKEN_ENV = "TUSHARE_TOKEN"
MARKET_LEDGER_NAME = "market_refresh_ledger.json"

TRADE_CALENDAR_COLUMNS = ("exchange", "cal_date", "is_open", "pretrade_date")
DAILY_COLUMNS = ("ts_code", "trade_date", "close", "pre_close", "pct_chg", "vol", "amount")
DAILY_BASIC_COLUMNS = (
    "ts_code",
    "trade_date",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "pe_ttm",
    "pb",
)
ADJ_FACTOR_COLUMNS = ("ts_code", "trade_date", "adj_factor")
MARKET_COLUMNS = (
    "ts_code",
    "trade_date",
    "close",
    "pre_close",
    "pct_chg",
    "vol",
    "amount",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "pe_ttm",
    "pb",
    "adj_factor",
)

HttpPost = Callable[[str, Mapping[str, Any], float], Mapping[str, Any]]
Sleep = Callable[[float], None]
Monotonic = Callable[[], float]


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


def refresh_market_cache(
    cache_dir: str | Path,
    start_date: str | date = "20260515",
    end_date: str | date | None = None,
    *,
    refresh: bool = False,
    token_env: str = DEFAULT_TOKEN_ENV,
    api_url: str = TUSHARE_API_URL,
    max_attempts: int = 3,
    page_size: int = 5000,
    max_pages: int = 100,
    min_interval_seconds: float = 0.3,
    retry_backoff_seconds: float = 0.25,
    timeout_seconds: float = 30.0,
    http_post: HttpPost | None = None,
    sleep_fn: Sleep = time.sleep,
    monotonic_fn: Monotonic = time.monotonic,
) -> dict[str, Any]:
    """Extend a directory market cache over its SSE open trading dates.

    The token is deliberately not accepted as an argument.  It is read only
    from ``token_env`` in the current process and is never stored in files or
    returned from this function.  A valid existing daily cache file is skipped
    unless ``refresh`` is explicitly set.
    """

    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    _validate_pagination(page_size, max_pages)
    if min_interval_seconds < 0:
        raise ValueError("min_interval_seconds must be non-negative")
    if retry_backoff_seconds < 0:
        raise ValueError("retry_backoff_seconds must be non-negative")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    start = _yyyymmdd(start_date, "start_date")
    end = _yyyymmdd(end_date or date.today(), "end_date")
    if start > end:
        raise ValueError("start_date must not be after end_date")

    token = _token_from_environment(token_env)
    cache_path = Path(cache_dir).expanduser().resolve()
    cache_path.mkdir(parents=True, exist_ok=True)
    ledger_path = cache_path / MARKET_LEDGER_NAME
    ledger = _load_market_ledger(ledger_path)
    post = http_post or _default_http_post
    limiter = _RequestStartLimiter(min_interval_seconds, sleep_fn, monotonic_fn)

    calendar_rows, _, _ = _request_page(
        api_name="trade_cal",
        token=token,
        params={"exchange": "SSE", "start_date": start, "end_date": end, "is_open": "1"},
        fields=TRADE_CALENDAR_COLUMNS,
        api_url=api_url,
        max_attempts=max_attempts,
        retry_backoff_seconds=retry_backoff_seconds,
        timeout_seconds=timeout_seconds,
        http_post=post,
        sleep_fn=sleep_fn,
        limiter=limiter,
    )
    open_dates = _write_missing_calendar_days(cache_path, calendar_rows, refresh=refresh)
    calendar_entries = ledger.setdefault("calendar", {})
    for calendar_date in open_dates:
        calendar_path = _calendar_file_for_date(cache_path, calendar_date)
        if calendar_path is not None:
            calendar_entries[calendar_date] = {
                "status": "valid",
                "calendar_file": calendar_path.name,
                "sha256": _sha256(calendar_path),
                "row_count": _csv_row_count(calendar_path),
                "updated_at_utc": _utc_now(),
            }

    fetched: list[str] = []
    skipped: list[str] = []
    failed: dict[str, str] = {}
    day_entries = ledger.setdefault("days", {})
    for trade_date in open_dates:
        market_path = cache_path / f"market_{trade_date}.csv"
        if not refresh and _valid_market_file(market_path, trade_date):
            prior_entry = day_entries.get(trade_date, {})
            prior_pagination = prior_entry.get("pagination") if isinstance(prior_entry, Mapping) else None
            day_entries[trade_date] = _market_ledger_entry(
                market_path,
                "skipped_valid",
                pagination=prior_pagination if isinstance(prior_pagination, Mapping) else None,
            )
            skipped.append(trade_date)
            continue

        try:
            rows, pagination = _fetch_market_day(
                trade_date,
                token=token,
                api_url=api_url,
                max_attempts=max_attempts,
                retry_backoff_seconds=retry_backoff_seconds,
                timeout_seconds=timeout_seconds,
                http_post=post,
                sleep_fn=sleep_fn,
                limiter=limiter,
                page_size=page_size,
                max_pages=max_pages,
            )
            _write_csv_atomic(market_path, MARKET_COLUMNS, rows)
            if not _valid_market_file(market_path, trade_date):
                raise ValueError("written market file did not pass schema validation")
            day_entries[trade_date] = _market_ledger_entry(
                market_path, "fetched", pagination=pagination
            )
            fetched.append(trade_date)
        except Exception as exc:  # Continue so a later retry can resume only failed dates.
            day_entries[trade_date] = {
                "status": "failed",
                "updated_at_utc": _utc_now(),
                "error_type": type(exc).__name__,
                "error": str(exc)[:500],
            }
            failed[trade_date] = f"{type(exc).__name__}: {exc}"

    ledger.update(
        {
            "schema_version": 1,
            "kind": "tushare_market_cache",
            "start_date": start,
            "end_date": end,
            "calendar_open_dates": open_dates,
            "page_size": page_size,
            "max_pages": max_pages,
            "min_interval_seconds": min_interval_seconds,
            "updated_at_utc": _utc_now(),
        }
    )
    _write_json_atomic(ledger_path, ledger)
    return {
        "cache_dir": str(cache_path),
        "ledger_path": str(ledger_path),
        "start_date": start,
        "end_date": end,
        "open_dates": open_dates,
        "fetched": fetched,
        "skipped": skipped,
        "failed": failed,
        "complete": not failed,
    }


def _fetch_market_day(
    trade_date: str,
    *,
    token: str,
    api_url: str,
    max_attempts: int,
    retry_backoff_seconds: float,
    timeout_seconds: float,
    http_post: HttpPost,
    sleep_fn: Sleep,
    limiter: _RequestStartLimiter,
    page_size: int,
    max_pages: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    daily, daily_pagination = _request_paginated_rows(
        api_name="daily",
        token=token,
        params={"trade_date": trade_date},
        fields=DAILY_COLUMNS,
        api_url=api_url,
        max_attempts=max_attempts,
        retry_backoff_seconds=retry_backoff_seconds,
        timeout_seconds=timeout_seconds,
        http_post=http_post,
        sleep_fn=sleep_fn,
        limiter=limiter,
        page_size=page_size,
        max_pages=max_pages,
        key_columns=("ts_code", "trade_date"),
    )
    daily_basic, daily_basic_pagination = _request_paginated_rows(
        api_name="daily_basic",
        token=token,
        params={"trade_date": trade_date},
        fields=DAILY_BASIC_COLUMNS,
        api_url=api_url,
        max_attempts=max_attempts,
        retry_backoff_seconds=retry_backoff_seconds,
        timeout_seconds=timeout_seconds,
        http_post=http_post,
        sleep_fn=sleep_fn,
        limiter=limiter,
        page_size=page_size,
        max_pages=max_pages,
        key_columns=("ts_code", "trade_date"),
    )
    adj_factor, adj_factor_pagination = _request_paginated_rows(
        api_name="adj_factor",
        token=token,
        params={"trade_date": trade_date},
        fields=ADJ_FACTOR_COLUMNS,
        api_url=api_url,
        max_attempts=max_attempts,
        retry_backoff_seconds=retry_backoff_seconds,
        timeout_seconds=timeout_seconds,
        http_post=http_post,
        sleep_fn=sleep_fn,
        limiter=limiter,
        page_size=page_size,
        max_pages=max_pages,
        key_columns=("ts_code", "trade_date"),
    )
    return _merge_market_rows(trade_date, daily, daily_basic, adj_factor), {
        "daily": daily_pagination,
        "daily_basic": daily_basic_pagination,
        "adj_factor": adj_factor_pagination,
    }


def _merge_market_rows(
    trade_date: str,
    daily: Sequence[Mapping[str, Any]],
    daily_basic: Sequence[Mapping[str, Any]],
    adj_factor: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if not daily:
        raise ValueError(f"daily returned no rows for open trade date {trade_date}")
    indexes = {
        "daily_basic": _index_rows(daily_basic, "daily_basic", trade_date),
        "adj_factor": _index_rows(adj_factor, "adj_factor", trade_date),
    }
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in daily:
        key = _market_key(row, "daily", trade_date)
        if key in seen:
            raise ValueError(f"daily returned duplicate market key {key!r}")
        seen.add(key)
        basic = indexes["daily_basic"].get(key)
        adjustment = indexes["adj_factor"].get(key)
        if basic is None or adjustment is None:
            missing = "daily_basic" if basic is None else "adj_factor"
            raise ValueError(f"{missing} missing market key {key!r}")
        combined = {column: "" for column in MARKET_COLUMNS}
        for source in (row, basic, adjustment):
            for column, value in source.items():
                if column in combined and value is not None:
                    combined[column] = value
        merged.append(combined)
    return merged


def _index_rows(
    rows: Sequence[Mapping[str, Any]], endpoint: str, trade_date: str
) -> dict[tuple[str, str], Mapping[str, Any]]:
    indexed: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in rows:
        key = _market_key(row, endpoint, trade_date)
        if key in indexed:
            raise ValueError(f"{endpoint} returned duplicate market key {key!r}")
        indexed[key] = row
    return indexed


def _market_key(row: Mapping[str, Any], endpoint: str, trade_date: str) -> tuple[str, str]:
    ts_code = _text(row.get("ts_code"))
    returned_date = _text(row.get("trade_date"))
    if not ts_code or returned_date != trade_date:
        raise ValueError(f"{endpoint} returned invalid ts_code/trade_date for {trade_date}")
    return ts_code, returned_date


def _request_paginated_rows(
    *,
    api_name: str,
    token: str,
    params: Mapping[str, Any],
    fields: Sequence[str],
    api_url: str,
    max_attempts: int,
    retry_backoff_seconds: float,
    timeout_seconds: float,
    http_post: HttpPost,
    sleep_fn: Sleep,
    limiter: _RequestStartLimiter,
    page_size: int,
    max_pages: int,
    key_columns: Sequence[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page_hashes: list[str] = []
    expected_fields: tuple[str, ...] | None = None
    terminal_page_row_count = 0
    for page_index in range(max_pages):
        offset = page_index * page_size
        page_params = {**params, "limit": page_size, "offset": offset}
        page_rows, response_fields, page_hash = _request_page(
            api_name=api_name,
            token=token,
            params=page_params,
            fields=fields,
            api_url=api_url,
            max_attempts=max_attempts,
            retry_backoff_seconds=retry_backoff_seconds,
            timeout_seconds=timeout_seconds,
            http_post=http_post,
            sleep_fn=sleep_fn,
            limiter=limiter,
        )
        if len(page_rows) > page_size:
            raise TushareApiError(f"{api_name} returned more than limit={page_size} rows")
        if expected_fields is None:
            expected_fields = response_fields
        elif response_fields != expected_fields:
            raise TushareApiError(f"{api_name} response fields changed between pages")
        if page_hash in page_hashes:
            raise TushareApiError(f"{api_name} repeated a page at offset={offset}")
        page_hashes.append(page_hash)
        rows.extend(page_rows)
        terminal_page_row_count = len(page_rows)
        if len(page_rows) < page_size:
            break
    else:
        raise TushareApiError(
            f"{api_name} reached max_pages={max_pages} without a short terminal page"
        )

    raw_row_count = len(rows)
    deduped = _dedupe_rows_after_fetch(rows, key_columns, api_name)
    return deduped, {
        "complete": True,
        "page_size": page_size,
        "page_count": len(page_hashes),
        "page_hashes": page_hashes,
        "terminal_page_row_count": terminal_page_row_count,
        "raw_row_count": raw_row_count,
        "row_count": len(deduped),
    }


def _dedupe_rows_after_fetch(
    rows: Sequence[Mapping[str, Any]], key_columns: Sequence[str], api_name: str
) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: dict[tuple[str, ...], dict[str, Any]] = {}
    for row in rows:
        materialized = dict(row)
        key = tuple(_text(materialized.get(column)) for column in key_columns)
        if any(not part for part in key):
            raise TushareApiError(f"{api_name} returned an incomplete pagination key {key!r}")
        previous = seen.get(key)
        if previous is None:
            seen[key] = materialized
            deduped.append(materialized)
        elif previous != materialized:
            raise TushareApiError(f"{api_name} returned conflicting duplicate key {key!r}")
    return deduped


def _request_page(
    *,
    api_name: str,
    token: str,
    params: Mapping[str, Any],
    fields: Sequence[str],
    api_url: str,
    max_attempts: int,
    retry_backoff_seconds: float,
    timeout_seconds: float,
    http_post: HttpPost,
    sleep_fn: Sleep,
    limiter: _RequestStartLimiter,
) -> tuple[list[dict[str, Any]], tuple[str, ...], str]:
    payload = {
        "api_name": api_name,
        "token": token,
        "params": dict(params),
        "fields": ",".join(fields),
    }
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
            response_fields = data.get("fields", list(fields))
            items = data.get("items", [])
            if not isinstance(response_fields, list) or not isinstance(items, list):
                raise TushareApiError(f"{api_name} response fields/items are invalid")
            field_names = tuple(str(field) for field in response_fields)
            return (
                _rows_from_items(response_fields, items, api_name),
                field_names,
                _page_hash(field_names, items),
            )
        except Exception as exc:
            last_error = exc
            if attempt == max_attempts:
                break
            delay = retry_backoff_seconds * (2 ** (attempt - 1))
            if delay:
                sleep_fn(delay)
    assert last_error is not None
    raise TushareApiError(f"{api_name} failed after {max_attempts} attempts: {last_error}") from last_error


def _page_hash(fields: Sequence[str], items: Sequence[Any]) -> str:
    encoded = json.dumps(
        {"fields": list(fields), "items": list(items)},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _rows_from_items(fields: Sequence[Any], items: Sequence[Any], api_name: str) -> list[dict[str, Any]]:
    column_names = [str(field) for field in fields]
    if len(set(column_names)) != len(column_names):
        raise TushareApiError(f"{api_name} response has duplicate field names")
    rows: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping):
            rows.append({str(key): value for key, value in item.items()})
            continue
        if not isinstance(item, list) or len(item) != len(column_names):
            raise TushareApiError(f"{api_name} response item does not match fields")
        rows.append(dict(zip(column_names, item, strict=True)))
    return rows


def _write_missing_calendar_days(
    cache_path: Path, rows: Sequence[Mapping[str, Any]], *, refresh: bool
) -> list[str]:
    open_dates: list[str] = []
    for row in rows:
        calendar_date = _text(row.get("cal_date"))
        if not calendar_date or not re.fullmatch(r"\d{8}", calendar_date):
            raise ValueError("trade_cal returned an invalid cal_date")
        if _text(row.get("is_open")) != "1":
            continue
        open_dates.append(calendar_date)
        calendar_path = cache_path / f"trade_cal_{calendar_date}.csv"
        if refresh or not _calendar_date_is_cached(cache_path, calendar_date):
            _write_csv_atomic(calendar_path, TRADE_CALENDAR_COLUMNS, [row])
    return sorted(set(open_dates))


def _calendar_date_is_cached(cache_path: Path, calendar_date: str) -> bool:
    return _calendar_file_for_date(cache_path, calendar_date) is not None


def _calendar_file_for_date(cache_path: Path, calendar_date: str) -> Path | None:
    for candidate in cache_path.glob("trade_cal_*.csv"):
        try:
            with candidate.open("r", encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames or not set(TRADE_CALENDAR_COLUMNS) <= set(reader.fieldnames):
                    continue
                for row in reader:
                    if _text(row.get("cal_date")) == calendar_date:
                        return candidate
        except (OSError, UnicodeDecodeError, csv.Error):
            continue
    return None


def _valid_market_file(path: Path, trade_date: str) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames or not set(MARKET_COLUMNS) <= set(reader.fieldnames):
                return False
            has_rows = False
            for row in reader:
                if not _text(row.get("ts_code")) or _text(row.get("trade_date")) != trade_date:
                    return False
                if not _text(row.get("close")) or not _text(row.get("pre_close")) or not _text(row.get("adj_factor")):
                    return False
                has_rows = True
            return has_rows
    except (OSError, UnicodeDecodeError, csv.Error):
        return False


def _market_ledger_entry(
    path: Path, status: str, *, pagination: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "status": status,
        "market_file": path.name,
        "sha256": _sha256(path),
        "row_count": _csv_row_count(path),
        "updated_at_utc": _utc_now(),
    }
    if pagination is not None:
        entry["pagination"] = dict(pagination)
    return entry


def _load_market_ledger(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": 1, "kind": "tushare_market_cache", "days": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema_version": 1, "kind": "tushare_market_cache", "days": {}}
    if not isinstance(payload, dict) or not isinstance(payload.get("days", {}), dict):
        return {"schema_version": 1, "kind": "tushare_market_cache", "days": {}}
    return payload


from .fileutil import write_text_atomic as _fu_write_text_atomic  # 8g: centralized in fileutil


def _write_csv_atomic(path: Path, fieldnames: Sequence[str], rows: Sequence[Mapping[str, Any]]) -> None:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({field: "" if row.get(field) is None else row.get(field) for field in fieldnames})
    _fu_write_text_atomic(path, buffer.getvalue(), fsync=False, newline="")


from .fileutil import write_json_atomic as _fu_write_json_atomic  # 8g: centralized in fileutil


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    _fu_write_json_atomic(path, payload, pretty=True, fsync=False)


def _default_http_post(url: str, payload: Mapping[str, Any], timeout_seconds: float) -> Mapping[str, Any]:
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "fund-holdings-market-refresh/0.2"},
        method="POST",
    )
    with urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310 - fixed official endpoint by default
        decoded = json.loads(response.read().decode("utf-8"))
    if not isinstance(decoded, Mapping):
        raise TushareApiError("Tushare response is not a JSON object")
    return decoded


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


def _csv_row_count(path: Path) -> int:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return sum(1 for _ in csv.DictReader(handle))


from .fileutil import sha256_file as _sha256  # 8a: centralized in fileutil


def _text(value: Any) -> str:
    return "" if value is None else str(value)


from .timeutil import now_utc as _utc_now  # 8c: centralized in timeutil
