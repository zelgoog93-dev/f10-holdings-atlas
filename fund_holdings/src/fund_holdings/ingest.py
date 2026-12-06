"""Restartable, batch-first Tushare ingestion for the provisional 2026Q2 snapshot."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import duckdb


TUSHARE_API_URL = "https://api.tushare.pro"
Q2_PERIOD = "2026-06-30"
Q2_PERIOD_KEY = "20260630"
MAX_REQUESTS_PER_MINUTE = 200
DEFAULT_MIN_INTERVAL_SECONDS = 60.0 / MAX_REQUESTS_PER_MINUTE
FUND_BASIC_PAGE_SIZE = 5000
FUND_BASIC_MAX_PAGES = 100
PORTFOLIO_MAX_PAGES = 10000
PORTFOLIO_PAGE_SIZE = 5000
FUND_BASIC_FIELDS = (
    "ts_code",
    "name",
    "management",
    "fund_type",
    "status",
    "found_date",
    "due_date",
    "list_date",
    "delist_date",
    "invest_type",
    "market",
)
EQUITY_LIKE_FUND_TYPES = {"股票型", "混合型"}
PORTFOLIO_FIELDS = (
    "ts_code",
    "ann_date",
    "end_date",
    "symbol",
    "mkv",
    "amount",
    "stk_mkv_ratio",
    "stk_float_ratio",
)
LEGACY_SNAPSHOT_SCHEMA = (
    ("fund_share_code", "VARCHAR"),
    ("stock_code", "VARCHAR"),
    ("stock_name", "VARCHAR"),
    ("report_period_end", "DATE"),
    ("announcement_date", "DATE"),
    ("asset_type", "VARCHAR"),
    ("asset_category", "VARCHAR"),
    ("shares", "DOUBLE"),
    ("market_value", "DOUBLE"),
    ("stock_mkv_ratio", "DOUBLE"),
    ("stock_float_ratio", "DOUBLE"),
    ("nav_pct", "DOUBLE"),
    ("period_price", "DOUBLE"),
    ("period_price_source", "VARCHAR"),
    ("industry_l1_name", "VARCHAR"),
    ("industry_l2_name", "VARCHAR"),
    ("industry_l3_name", "VARCHAR"),
    ("industry_source", "VARCHAR"),
    ("concept_tags", "VARCHAR"),
    ("concept_source", "VARCHAR"),
    ("fund_name", "VARCHAR"),
    ("fund_company", "VARCHAR"),
    ("fund_type", "VARCHAR"),
    ("fund_manager", "VARCHAR"),
    ("provider", "VARCHAR"),
    ("source_rank", "VARCHAR"),
    ("confidence", "VARCHAR"),
    ("source_file", "VARCHAR"),
    ("source_row_number", "BIGINT"),
)
COVERAGE_SCHEMA = (
    ("fund_share_code", "VARCHAR"),
    ("fund_name", "VARCHAR"),
    ("fund_company", "VARCHAR"),
    ("fund_type", "VARCHAR"),
    ("fund_status", "VARCHAR"),
    ("found_date", "DATE"),
    ("due_date", "DATE"),
    ("list_date", "DATE"),
    ("delist_date", "DATE"),
    ("invest_type", "VARCHAR"),
    ("fund_market", "VARCHAR"),
    ("universe_source", "VARCHAR"),
    ("eligibility_reason", "VARCHAR"),
    ("eligibility_override_reason", "VARCHAR"),
    ("universe_eligible_count", "BIGINT"),
    ("universe_excluded_count", "BIGINT"),
    ("universe_exclusion_counts_json", "VARCHAR"),
    ("report_period_end", "DATE"),
    ("coverage_status", "VARCHAR"),
    ("request_state", "VARCHAR"),
    ("request_mode", "VARCHAR"),
    ("row_count", "BIGINT"),
    ("a_share_row_count", "BIGINT"),
    ("max_ann_date", "DATE"),
    ("payload_hash", "VARCHAR"),
    ("csv_hash", "VARCHAR"),
    ("retries", "BIGINT"),
    ("error_category", "VARCHAR"),
    ("disclosure_confirmed", "BOOLEAN"),
    ("is_confirmed_disclosure", "BOOLEAN"),
    ("release_status", "VARCHAR"),
    ("coverage_as_of", "VARCHAR"),
)
CONFIRMED_COVERAGE = {"DISCLOSED_WITH_A_SHARE_ROWS", "DISCLOSED_NO_A_SHARE_ROWS"}


class TushareRequestError(RuntimeError):
    """Provider failure with a sanitized category suitable for the ledger."""

    def __init__(self, category: str) -> None:
        super().__init__(category)
        self.category = category


class GlobalRateLimiter:
    """Serialize request starts so all worker threads honor the provider quota."""

    def __init__(self, minimum_interval: float) -> None:
        self.minimum_interval = max(0.0, minimum_interval)
        self._lock = threading.Lock()
        self._next_request_at = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next_request_at - now)
            self._next_request_at = max(now, self._next_request_at) + self.minimum_interval
        if delay:
            time.sleep(delay)


class TaskLedger:
    """Append-only JSONL ledger; a partial final line is ignored during resume."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def latest(self) -> dict[str, dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        if not self.path.exists():
            return latest
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                fund_id = str(record.get("fund_id") or "")
                if fund_id:
                    latest[fund_id] = record
        return latest

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        saved = {**record, "recorded_at": _now_utc()}
        encoded = _canonical_json(saved) + "\n"
        with self._lock, self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        return saved


def fetch_q2(
    *,
    raw_dir: str | Path,
    ledger_path: str | Path,
    snapshot_path: str | Path,
    coverage_path: str | Path,
    period: str = Q2_PERIOD,
    schema_db: str | Path | None = None,
    metadata_db: str | Path | None = None,
    schema_table: str = "research.fund_holding_snapshot_ready",
    concurrency: int = 4,
    retries: int = 3,
    backoff_seconds: float = 1.0,
    min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
    page_size: int = 5000,
    timeout_seconds: float = 60.0,
    fallback_mode: str = "none",
    fallback_fund_ids: tuple[str, ...] = (),
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Fetch provisional Q2 holdings without modifying either DuckDB warehouse."""

    period_key = _period_key(period)
    if period_key not in {"20260630", "20260930"}:
        raise ValueError("This ingestion command accepts 2026-06-30 or 2026-09-30.")
    period = f"{period_key[:4]}-{period_key[4:6]}-{period_key[6:8]}"
    if concurrency < 1:
        raise ValueError("concurrency must be positive")
    if retries < 0:
        raise ValueError("retries must be non-negative")
    if not 1 <= page_size <= 5000:
        raise ValueError("page_size must be between 1 and 5000")
    if fallback_mode not in {"none", "failed", "all"}:
        raise ValueError("fallback_mode must be one of: none, failed, all")
    token = os.environ.get("TUSHARE_TOKEN")
    if not token:
        raise RuntimeError("TUSHARE_TOKEN is not set in this process environment.")

    raw_dir = Path(raw_dir).expanduser().resolve()
    ledger = TaskLedger(Path(ledger_path).expanduser().resolve())
    snapshot_path = Path(snapshot_path).expanduser().resolve()
    coverage_path = Path(coverage_path).expanduser().resolve()
    raw_root = raw_dir / period_key
    fund_dir = raw_root / "funds"
    fund_dir.mkdir(parents=True, exist_ok=True)
    limiter = GlobalRateLimiter(min_interval_seconds)

    basic_universe, basic_retries = _fetch_fund_universe(
        token=token,
        limiter=limiter,
        retries=retries,
        backoff_seconds=backoff_seconds,
        timeout_seconds=timeout_seconds,
    )
    legacy_universe = _load_existing_fund_universe(schema_db, schema_table)
    published_universe = _load_published_fund_universe(metadata_db)
    fund_metadata_rows = _merge_fund_universes(
        legacy_universe,
        published_universe,
        basic_universe,
    )
    fund_metadata = {str(row["ts_code"]): row for row in fund_metadata_rows}
    universe, evaluated_exclusions = _eligible_fund_universe(basic_universe, period_key)
    fund_basic_eligible_count = len(universe)
    fund_basic_eligible_status_counts = Counter(str(row.get("status") or "UNKNOWN") for row in universe)

    stage_dir = Path(tempfile.mkdtemp(prefix="batch-", dir=raw_root))
    try:
        try:
            batch = _fetch_batch_to_staging(
                token=token,
                limiter=limiter,
                stage_dir=stage_dir,
                retries=retries,
                backoff_seconds=backoff_seconds,
                timeout_seconds=timeout_seconds,
                page_size=page_size,
                period=period,
                progress=progress,
            )
        except TushareRequestError as exc:
            batch = {
                "pages": 0,
                "rows": 0,
                "retries": getattr(exc, "retries", retries),
                "pagination": "initial_page_failed",
                "error_category": exc.category,
            }
        records = ledger.latest()
        batch_records = _publish_batch_staging(
            stage_dir=stage_dir,
            fund_dir=fund_dir,
            fund_metadata=fund_metadata,
            period=period,
            ledger=ledger,
            batch_complete=not _batch_page_failed(batch),
            batch_error_category=batch.get("error_category"),
            batch_pagination=str(batch.get("pagination") or "unknown"),
            progress=progress,
        )
        records.update(batch_records)

        universe_by_id = {str(row["ts_code"]): row for row in universe}
        exclusions_by_id = {str(row["ts_code"]): row for row in evaluated_exclusions}
        batch_disclosed_ids = {
            fund_id
            for fund_id, record in batch_records.items()
            if record.get("coverage_status") in CONFIRMED_COVERAGE
        }
        batch_disclosed_additions: list[dict[str, Any]] = []
        for fund_id in sorted(batch_disclosed_ids - set(universe_by_id)):
            metadata = dict(fund_metadata.get(fund_id, _empty_fund_metadata(fund_id)))
            previous_exclusion = exclusions_by_id.get(fund_id, {}).get("exclusion_reason")
            metadata.update(
                {
                    "universe_source": "batch_disclosed",
                    "eligibility_reason": "batch_disclosed_for_report_period",
                    "eligibility_override_reason": previous_exclusion,
                }
            )
            universe_by_id[fund_id] = metadata
            fund_metadata[fund_id] = metadata
            batch_disclosed_additions.append(
                {"ts_code": fund_id, "previous_exclusion_reason": previous_exclusion}
            )

        universe = [universe_by_id[fund_id] for fund_id in sorted(universe_by_id)]
        final_exclusions = [
            row for row in evaluated_exclusions if str(row["ts_code"]) not in batch_disclosed_ids
        ]
        evaluated_exclusion_counts = Counter(str(row["exclusion_reason"]) for row in evaluated_exclusions)
        final_exclusion_counts = Counter(str(row["exclusion_reason"]) for row in final_exclusions)
        universe_metadata = {
            "fund_basic_row_count": len(basic_universe),
            "fund_basic_eligible_count": fund_basic_eligible_count,
            "fund_basic_eligible_status_counts": dict(sorted(fund_basic_eligible_status_counts.items())),
            "historical_metadata_row_count": len(legacy_universe),
            "published_metadata_row_count": len(published_universe),
            "historical_rows_admitted_without_current_metadata": 0,
            "batch_disclosed_code_count": len(batch_disclosed_ids),
            "batch_disclosed_addition_count": len(batch_disclosed_additions),
            "eligible_count": len(universe),
            "excluded_count": len(final_exclusions),
            "evaluated_exclusion_counts": dict(sorted(evaluated_exclusion_counts.items())),
            "exclusion_counts": dict(sorted(final_exclusion_counts.items())),
        }
        _write_json_atomic(
            raw_root / "fund_universe.json",
            {
                "period": period,
                "period_key": period_key,
                "metadata": universe_metadata,
                "batch_disclosed_additions": batch_disclosed_additions,
                "excluded_funds": final_exclusions,
                "funds": universe,
            },
        )

        universe_ids = {str(fund["ts_code"]) for fund in universe}
        batch_seen_ids = set(batch_records)
        requested_anomalies = {fund_id for fund_id in fallback_fund_ids if fund_id in universe_ids}
        if fallback_mode == "all":
            fallback_candidates = {
                fund_id
                for fund_id in universe_ids
                if records.get(fund_id, {}).get("coverage_status") not in CONFIRMED_COVERAGE
                or not _valid_resumed_raw(records.get(fund_id, {}), fund_dir)
            }
        elif fallback_mode == "failed" and _batch_page_failed(batch):
            # A fund can span multiple bulk pages. Once any page fails, even a
            # previously seen fund may be truncated and must be fetched again.
            fallback_candidates = set(universe_ids)
        else:
            fallback_candidates = set()
        fallback_candidates.update(requested_anomalies)

        not_requested_ids = (universe_ids - batch_seen_ids) - fallback_candidates
        for fund_id in sorted(not_requested_ids):
            records[fund_id] = ledger.append(
                _record_not_requested(fund_id, fallback_mode, batch.get("error_category"))
            )

        fallback_funds: list[dict[str, Any]] = []
        for fund in universe:
            fund_id = str(fund["ts_code"])
            if fund_id not in fallback_candidates:
                continue
            record = records.get(fund_id)
            if fund_id not in requested_anomalies and record and _valid_resumed_raw(record, fund_dir):
                resumed = ledger.append({**record, "request_state": "RESUMED_VALID", "request_mode": "resume"})
                records[fund_id] = resumed
                continue
            fallback_funds.append(fund)

        fallback_records = _fetch_fallbacks(
            funds=fallback_funds,
            progress=progress,
            token=token,
            limiter=limiter,
            fund_dir=fund_dir,
            period=period,
            ledger=ledger,
            concurrency=concurrency,
            retries=retries,
            backoff_seconds=backoff_seconds,
            timeout_seconds=timeout_seconds,
        )
        records.update(fallback_records)

        # Reload after all append operations so stale, unrelated task records remain resumable.
        all_records = {key: value for key, value in ledger.latest().items() if key in universe_ids}
        snapshot_schema, schema_source = _snapshot_schema(schema_db, schema_table)
        snapshot_rows = _write_supplemental_snapshot(
            snapshot_path=snapshot_path,
            fund_dir=fund_dir,
            records=all_records,
            fund_metadata=fund_metadata,
            schema=snapshot_schema,
            period=period,
        )
        coverage_counts = _write_coverage(
            coverage_path=coverage_path,
            universe=universe,
            records=all_records,
            universe_metadata=universe_metadata,
            period=period,
        )
    finally:
        _remove_tree(stage_dir)

    return {
        "period": period,
        "fund_count": len(universe),
        "fund_basic_row_count": universe_metadata["fund_basic_row_count"],
        "fund_basic_eligible_count": universe_metadata["fund_basic_eligible_count"],
        "fund_basic_eligible_status_counts": universe_metadata["fund_basic_eligible_status_counts"],
        "legacy_universe_fund_count": len(legacy_universe),
        "published_metadata_fund_count": len(published_universe),
        "batch_disclosed_addition_count": universe_metadata["batch_disclosed_addition_count"],
        "universe_excluded_count": universe_metadata["excluded_count"],
        "universe_evaluated_exclusion_counts": universe_metadata["evaluated_exclusion_counts"],
        "universe_exclusion_counts": universe_metadata["exclusion_counts"],
        "batch_pages": batch["pages"],
        "batch_rows": batch["rows"],
        "batch_retries": batch["retries"],
        "batch_pagination": batch["pagination"],
        "batch_complete": not _batch_page_failed(batch),
        "batch_error_category": batch.get("error_category"),
        "fallback_mode": fallback_mode,
        "fallback_candidates": len(fallback_candidates),
        "fallback_requested": len(fallback_funds),
        "not_requested": len(not_requested_ids),
        "coverage": dict(sorted(coverage_counts.items())),
        "snapshot_rows": snapshot_rows,
        "schema_source": schema_source,
        "raw_dir": str(raw_root),
        "ledger_path": str(ledger.path),
        "snapshot_path": str(snapshot_path),
        "coverage_path": str(coverage_path),
        "fund_basic_retries": basic_retries,
    }


def _fetch_fund_universe(
    *,
    token: str,
    limiter: GlobalRateLimiter,
    retries: int,
    backoff_seconds: float,
    timeout_seconds: float,
) -> tuple[list[dict[str, Any]], int]:
    rows: list[dict[str, Any]] = []
    retry_total = 0
    for market in ("E", "O"):
        seen_page_hashes: set[str] = set()
        for page_index in range(FUND_BASIC_MAX_PAGES):
            offset = page_index * FUND_BASIC_PAGE_SIZE
            fields, items, used_retries = _call_with_retry(
                token=token,
                api_name="fund_basic",
                params={"market": market, "limit": FUND_BASIC_PAGE_SIZE, "offset": offset},
                fields=FUND_BASIC_FIELDS,
                limiter=limiter,
                retries=retries,
                backoff_seconds=backoff_seconds,
                timeout_seconds=timeout_seconds,
            )
            retry_total += used_retries
            page_hash = _payload_hash(fields, items)
            if items and page_hash in seen_page_hashes:
                raise RuntimeError(f"fund_basic repeated a page for market={market!r} at offset={offset}")
            seen_page_hashes.add(page_hash)
            market_rows = _rows_as_dicts(fields, items)
            for row in market_rows:
                if row.get("market") in (None, ""):
                    row["market"] = market
            rows.extend(market_rows)
            if len(items) < FUND_BASIC_PAGE_SIZE:
                break
        else:
            raise RuntimeError(
                f"fund_basic reached max_pages={FUND_BASIC_MAX_PAGES} for market={market!r}"
            )
    unique: dict[str, dict[str, Any]] = {}
    for row in rows:
        fund_id = str(row.get("ts_code") or "").strip()
        if fund_id:
            target = unique.setdefault(fund_id, _empty_fund_metadata(fund_id))
            for key in FUND_BASIC_FIELDS[1:]:
                if row.get(key) not in (None, ""):
                    target[key] = row[key]
    return [unique[fund_id] for fund_id in sorted(unique)], retry_total


def _load_existing_fund_universe(
    schema_db: str | Path | None,
    schema_table: str,
) -> list[dict[str, Any]]:
    """Read Q1-known share codes without changing the source warehouse."""

    if schema_db is None:
        return []
    path = Path(schema_db).expanduser().resolve()
    if not path.is_file():
        return []
    try:
        with duckdb.connect(str(path), read_only=True) as conn:
            legacy_columns = {name for name, _ in _describe_relation(conn, schema_table)}
            if "fund_share_code" in legacy_columns:
                return _select_fund_universe(
                    conn,
                    schema_table,
                    name_column="fund_name" if "fund_name" in legacy_columns else None,
                    company_column="fund_company" if "fund_company" in legacy_columns else None,
                    type_column="fund_type" if "fund_type" in legacy_columns else None,
                )
            v2_relation = "core.fact_share_stock_disclosure"
            v2_columns = {name for name, _ in _describe_relation(conn, v2_relation)}
            if "fund_share_code" in v2_columns:
                return _select_fund_universe(
                    conn,
                    v2_relation,
                    name_column="share_name" if "share_name" in v2_columns else None,
                    company_column="fund_company_namespace" if "fund_company_namespace" in v2_columns else None,
                    type_column=None,
                )
    except duckdb.Error:
        return []
    return []


def _load_published_fund_universe(metadata_db: str | Path | None) -> list[dict[str, Any]]:
    """Read the last published Q2 metadata without admitting its coverage rows."""

    if metadata_db is None:
        return []
    path = Path(metadata_db).expanduser().resolve()
    if not path.is_file():
        return []
    relation = "staging.fund_disclosure_coverage_raw"
    try:
        with duckdb.connect(str(path), read_only=True) as conn:
            columns = {name for name, _ in _describe_relation(conn, relation)}
            if "fund_share_code" not in columns:
                return []
            field_map = {
                "ts_code": "fund_share_code",
                "name": "fund_name",
                "management": "fund_company",
                "fund_type": "fund_type",
                "status": "fund_status",
                "found_date": "found_date",
                "due_date": "due_date",
                "list_date": "list_date",
                "delist_date": "delist_date",
                "invest_type": "invest_type",
                "market": "fund_market",
            }
            projections = []
            for target, source in field_map.items():
                if source in columns:
                    projections.append(f"{_quote_identifier(source)} AS {_quote_identifier(target)}")
                else:
                    projections.append(f"CAST(NULL AS VARCHAR) AS {_quote_identifier(target)}")
            rows = conn.execute(
                f"SELECT DISTINCT {', '.join(projections)} FROM {_relation_identifier(relation)} "
                f"WHERE {_quote_identifier('fund_share_code')} IS NOT NULL"
            ).fetchall()
    except duckdb.Error:
        return []
    targets = tuple(field_map)
    return [
        dict(zip(targets, row, strict=True))
        for row in rows
        if str(row[0] or "").strip()
    ]


def _select_fund_universe(
    conn: duckdb.DuckDBPyConnection,
    relation: str,
    *,
    name_column: str | None,
    company_column: str | None,
    type_column: str | None,
) -> list[dict[str, Any]]:
    relation_identifier = _relation_identifier(relation)
    fields = [
        f"{_quote_identifier('fund_share_code')} AS fund_id",
        f"{_quote_identifier(name_column)} AS name" if name_column else "CAST(NULL AS VARCHAR) AS name",
        f"{_quote_identifier(company_column)} AS management" if company_column else "CAST(NULL AS VARCHAR) AS management",
        f"{_quote_identifier(type_column)} AS fund_type" if type_column else "CAST(NULL AS VARCHAR) AS fund_type",
    ]
    rows = conn.execute(
        f"SELECT DISTINCT {', '.join(fields)} FROM {relation_identifier} "
        f"WHERE {_quote_identifier('fund_share_code')} IS NOT NULL"
    ).fetchall()
    return [
        {
            "ts_code": str(row[0]).strip(),
            "name": row[1],
            "management": row[2],
            "fund_type": row[3],
            "status": None,
            "found_date": None,
            "due_date": None,
            "list_date": None,
            "delist_date": None,
            "invest_type": None,
            "market": None,
        }
        for row in rows
        if str(row[0] or "").strip()
    ]


def _merge_fund_universes(*sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for source in sources:
        for row in source:
            fund_id = str(row.get("ts_code") or "").strip()
            if not fund_id:
                continue
            target = merged.setdefault(fund_id, _empty_fund_metadata(fund_id))
            for key in FUND_BASIC_FIELDS[1:]:
                value = row.get(key)
                if value not in (None, ""):
                    target[key] = value
    return [merged[fund_id] for fund_id in sorted(merged)]


def _eligible_fund_universe(
    current: list[dict[str, Any]],
    report_period: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    eligible: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for row in current:
        reason = _fund_exclusion_reason(row, report_period)
        if reason is None:
            status = str(row.get("status") or "").strip().upper()
            active_reason = "status_l_at_report_period" if status == "L" else "active_at_report_period"
            eligible.append(
                {
                    **row,
                    "universe_source": "fund_basic",
                    "eligibility_reason": active_reason,
                    "eligibility_override_reason": None,
                }
            )
        else:
            excluded.append({**row, "exclusion_reason": reason})
    return eligible, excluded


def _fund_exclusion_reason(row: dict[str, Any], report_period: str) -> str | None:
    fund_type = str(row.get("fund_type") or "").strip()
    if fund_type not in EQUITY_LIKE_FUND_TYPES:
        return "fund_type_not_equity_like"
    found_date = _valid_date_key(row.get("found_date"))
    if found_date is None:
        return "missing_found_date"
    if found_date > report_period:
        return "founded_after_report_period"
    delist_date = _valid_date_key(row.get("delist_date"))
    if delist_date is not None and delist_date < report_period:
        return "delisted_before_report_period"
    due_date = _valid_date_key(row.get("due_date"))
    if due_date is not None and due_date < report_period:
        return "due_before_report_period"
    status = str(row.get("status") or "").strip().upper()
    if status == "L":
        return None
    if (delist_date is not None and delist_date >= report_period) or (
        due_date is not None and due_date >= report_period
    ):
        return None
    return "not_active_at_report_period"


def _empty_fund_metadata(fund_id: str) -> dict[str, Any]:
    return {"ts_code": fund_id, **{field: None for field in FUND_BASIC_FIELDS[1:]}}


def _fetch_batch_to_staging(
    *,
    token: str,
    limiter: GlobalRateLimiter,
    stage_dir: Path,
    retries: int,
    backoff_seconds: float,
    timeout_seconds: float,
    page_size: int,
    period: str = Q2_PERIOD,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    seen_hashes: set[str] = set()
    pages = 0
    rows = 0
    retry_total = 0

    def fetch_page(offset: int) -> tuple[list[str], list[list[Any]], int, str]:
        fields, items, used_retries = _call_with_retry(
            token=token,
            api_name="fund_portfolio",
            params={"period": _period_key(period), "offset": offset, "limit": page_size},
            fields=PORTFOLIO_FIELDS,
            limiter=limiter,
            retries=retries,
            backoff_seconds=backoff_seconds,
            timeout_seconds=timeout_seconds,
        )
        if progress:
            progress({"stage": "batch", "offset": offset, "page_rows": len(items)})
        return fields, items, used_retries, _payload_hash(fields, items)

    fields, items, used_retries, response_hash = fetch_page(0)
    pages += 1
    rows += len(items)
    retry_total += used_retries
    seen_hashes.add(response_hash)
    _append_batch_rows(stage_dir, fields, items, used_retries)
    if len(items) < page_size:
        return {"pages": pages, "rows": rows, "retries": retry_total, "pagination": "single_page_short", "error_category": None}

    try:
        fields, items, used_retries, response_hash = fetch_page(page_size)
    except TushareRequestError as exc:
        return {
            "pages": pages,
            "rows": rows,
            "retries": retry_total,
            "pagination": "offset_probe_failed",
            "error_category": exc.category,
        }
    pages += 1
    retry_total += used_retries
    if items and response_hash in seen_hashes:
        return {
            "pages": pages,
            "rows": rows,
            "retries": retry_total,
            "pagination": "offset_ignored_response_hash",
            "error_category": "PAGINATION_ANOMALY",
        }
    rows += len(items)
    seen_hashes.add(response_hash)
    _append_batch_rows(stage_dir, fields, items, used_retries)
    if len(items) < page_size:
        return {"pages": pages, "rows": rows, "retries": retry_total, "pagination": "offset_verified", "error_category": None}

    offset = page_size * 2
    while offset < page_size * PORTFOLIO_MAX_PAGES:
        try:
            fields, items, used_retries, response_hash = fetch_page(offset)
        except TushareRequestError as exc:
            return {
                "pages": pages,
                "rows": rows,
                "retries": retry_total,
                "pagination": "offset_failed_after_probe",
                "error_category": exc.category,
            }
        pages += 1
        retry_total += used_retries
        if items and response_hash in seen_hashes:
            return {
                "pages": pages,
                "rows": rows,
                "retries": retry_total,
                "pagination": "duplicate_page_hash",
                "error_category": "PAGINATION_ANOMALY",
            }
        rows += len(items)
        seen_hashes.add(response_hash)
        _append_batch_rows(stage_dir, fields, items, used_retries)
        if len(items) < page_size:
            return {"pages": pages, "rows": rows, "retries": retry_total, "pagination": "offset_verified", "error_category": None}
        offset += page_size
    return {
        "pages": pages, "rows": rows, "retries": retry_total,
        "pagination": "max_pages_reached", "error_category": "PAGINATION_ANOMALY",
    }


def _append_batch_rows(stage_dir: Path, fields: list[str], items: list[list[Any]], retries: int) -> None:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in _rows_as_dicts(fields, items):
        fund_id = str(row.get("ts_code") or "").strip()
        if fund_id:
            grouped.setdefault(fund_id, []).append(row)
    for fund_id, rows in grouped.items():
        path = stage_dir / f"{_safe_name(fund_id)}.jsonl"
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            for row in rows:
                handle.write(_canonical_json({"row": row, "retries": retries}) + "\n")


def _publish_batch_staging(
    *,
    stage_dir: Path,
    fund_dir: Path,
    fund_metadata: dict[str, dict[str, Any]],
    period: str,
    ledger: TaskLedger,
    batch_complete: bool = True,
    batch_error_category: str | None = None,
    batch_pagination: str = "unknown",
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for path in sorted(stage_dir.glob("*.jsonl")):
        entries = []
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                entries.append(json.loads(line))
        if not entries:
            continue
        rows = [entry["row"] for entry in entries]
        fund_id = str(rows[0].get("ts_code") or "").strip()
        if not fund_id:
            continue
        record = _record_response(
            fund_id=fund_id,
            fund=fund_metadata.get(fund_id, {"ts_code": fund_id}),
            fields=list(PORTFOLIO_FIELDS),
            items=[[row.get(field) for field in PORTFOLIO_FIELDS] for row in rows],
            source="batch",
            period=period,
            fund_dir=fund_dir,
            retries=sum(int(entry.get("retries") or 0) for entry in entries),
        )
        if not batch_complete:
            record.update(
                {
                    "request_state": f"BATCH_INCOMPLETE_{batch_pagination.upper()}",
                    "coverage_status": "CALL_FAILED",
                    "error_category": batch_error_category or "INCOMPLETE_BATCH_PAGINATION",
                }
            )
        records[fund_id] = ledger.append(record)
        if progress and len(records) % 250 == 0:
            progress({"stage": "raw_publish", "completed_shares": len(records)})
    return records


def _fetch_fallbacks(
    *,
    funds: list[dict[str, Any]],
    token: str,
    limiter: GlobalRateLimiter,
    fund_dir: Path,
    period: str,
    ledger: TaskLedger,
    concurrency: int,
    retries: int,
    backoff_seconds: float,
    timeout_seconds: float,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, dict[str, Any]]:
    def worker(fund: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        fund_id = str(fund["ts_code"])
        try:
            fields, items, used_retries = _fetch_fund_portfolio_pages(
                token=token,
                fund_id=fund_id,
                period=period,
                limiter=limiter,
                retries=retries,
                backoff_seconds=backoff_seconds,
                timeout_seconds=timeout_seconds,
            )
            return fund_id, _record_response(
                fund_id=fund_id,
                fund=fund,
                fields=fields,
                items=items,
                source="fallback",
                period=period,
                fund_dir=fund_dir,
                retries=used_retries,
            )
        except TushareRequestError as exc:
            return fund_id, _record_failure(fund_id, "fallback", exc.category, getattr(exc, "retries", retries))

    records: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="tushare-fallback") as executor:
        futures = [executor.submit(worker, fund) for fund in funds]
        for future in as_completed(futures):
            fund_id, record = future.result()
            records[fund_id] = ledger.append(record)
            if progress and (len(records) % 25 == 0 or len(records) == len(funds)):
                progress({"stage": "fallback", "completed": len(records), "total": len(funds)})
    return records


def _fetch_fund_portfolio_pages(
    *, token: str, fund_id: str, limiter: GlobalRateLimiter, retries: int,
    backoff_seconds: float, timeout_seconds: float, period: str = Q2_PERIOD,
) -> tuple[list[str], list[list[Any]], int]:
    """Require a terminal page before a per-fund response is confirmed."""
    items: list[list[Any]] = []
    seen: set[str] = set()
    retry_total = 0
    first_fields: list[str] | None = None
    for page in range(PORTFOLIO_MAX_PAGES):
        fields, page_items, used_retries = _call_with_retry(
            token=token, api_name="fund_portfolio",
            params={"ts_code": fund_id, "period": _period_key(period),
                    "limit": PORTFOLIO_PAGE_SIZE, "offset": page * PORTFOLIO_PAGE_SIZE},
            fields=PORTFOLIO_FIELDS, limiter=limiter, retries=retries,
            backoff_seconds=backoff_seconds, timeout_seconds=timeout_seconds,
        )
        retry_total += used_retries
        if first_fields is not None and fields != first_fields:
            raise TushareRequestError("SCHEMA_DRIFT")
        first_fields = fields
        page_hash = _payload_hash(fields, page_items)
        if page_items and page_hash in seen:
            raise TushareRequestError("PAGINATION_ANOMALY")
        seen.add(page_hash)
        if any(str(row.get("ts_code")) != fund_id for row in _rows_as_dicts(fields, page_items)):
            raise TushareRequestError("WRONG_FUND_RESPONSE")
        items.extend(page_items)
        if len(page_items) < PORTFOLIO_PAGE_SIZE:
            return fields, items, retry_total
    raise TushareRequestError("PAGINATION_ANOMALY")


def _record_response(
    *,
    fund_id: str,
    fund: dict[str, Any],
    fields: list[str],
    items: list[list[Any]],
    source: str,
    period: str,
    fund_dir: Path,
    retries: int,
) -> dict[str, Any]:
    stored_items = _sorted_unique_items(fields, items)
    paths = _write_raw_pair(fund_dir, fund_id, fields, stored_items, source, period)
    rows = _rows_as_dicts(fields, stored_items)
    target_rows = [row for row in rows if _period_key(row.get("end_date")) == _period_key(period)]
    a_share_rows = [row for row in target_rows if _is_a_share(row.get("symbol"))]
    if target_rows and any(not str(row.get("symbol") or "").strip() for row in target_rows):
        state = "MALFORMED_TARGET_RESPONSE"
        coverage_status = "CALL_FAILED"
    elif a_share_rows:
        state = f"DISCLOSED_WITH_A_SHARE_ROWS_{source.upper()}"
        coverage_status = "DISCLOSED_WITH_A_SHARE_ROWS"
    elif target_rows and all(str(row.get("symbol") or "").strip() for row in target_rows):
        state = f"DISCLOSED_NO_A_SHARE_ROWS_{source.upper()}"
        coverage_status = "DISCLOSED_NO_A_SHARE_ROWS"
    elif rows:
        state = f"NO_TARGET_PERIOD_{source.upper()}"
        coverage_status = "NOT_AVAILABLE"
    else:
        state = "EMPTY_UNCONFIRMED"
        coverage_status = "NOT_AVAILABLE"
    return {
        "fund_id": fund_id,
        "request_state": state,
        "request_mode": source,
        "row_count": len(target_rows),
        "a_share_row_count": len(a_share_rows),
        "max_ann_date": _max_date(row.get("ann_date") for row in target_rows),
        "payload_hash": paths["payload_hash"],
        "csv_hash": paths["csv_hash"],
        "retries": retries,
        "error_category": "MISSING_SECURITY_KEY" if state == "MALFORMED_TARGET_RESPONSE" else None,
        "coverage_status": coverage_status,
        "raw_json": paths["json"],
        "raw_csv": paths["csv"],
        "fund_name": fund.get("name"),
        "fund_company": fund.get("management"),
        "fund_type": fund.get("fund_type"),
    }


def _record_failure(fund_id: str, source: str, error_category: str, retries: int) -> dict[str, Any]:
    return {
        "fund_id": fund_id,
        "request_state": "FETCH_FAILED",
        "request_mode": source,
        "row_count": 0,
        "a_share_row_count": 0,
        "max_ann_date": None,
        "payload_hash": None,
        "csv_hash": None,
        "retries": retries,
        "error_category": error_category,
        "coverage_status": "CALL_FAILED",
    }


def _record_not_requested(fund_id: str, fallback_mode: str, error_category: str | None) -> dict[str, Any]:
    return {
        "fund_id": fund_id,
        "request_state": "NOT_REQUESTED",
        "request_mode": fallback_mode,
        "row_count": 0,
        "a_share_row_count": 0,
        "max_ann_date": None,
        "payload_hash": None,
        "csv_hash": None,
        "retries": 0,
        "error_category": error_category,
        "coverage_status": "NOT_AVAILABLE",
    }


def _batch_page_failed(batch: dict[str, Any]) -> bool:
    return batch["pagination"] in {
        "initial_page_failed",
        "offset_probe_failed",
        "offset_failed_after_probe",
        "offset_ignored_response_hash",
        "duplicate_page_hash",
        "max_pages_reached",
    }


def _write_supplemental_snapshot(
    *,
    snapshot_path: Path,
    fund_dir: Path,
    records: dict[str, dict[str, Any]],
    fund_metadata: dict[str, dict[str, Any]],
    schema: tuple[tuple[str, str], ...],
    period: str = Q2_PERIOD,
) -> int:
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", delete=False, dir=snapshot_path.parent) as handle:
        ndjson_path = Path(handle.name)
        row_count = 0
        for fund_id in sorted(records):
            record = records[fund_id]
            if record.get("coverage_status") != "DISCLOSED_WITH_A_SHARE_ROWS":
                continue
            if not _valid_resumed_raw(record, fund_dir):
                handle.close()
                ndjson_path.unlink(missing_ok=True)
                raise RuntimeError(f"confirmed share has invalid raw evidence: {fund_id}")
            payload = _read_raw_json(record)
            fund = fund_metadata.get(fund_id, {})
            fields = list(payload["fields"])
            for source_row_number, item in enumerate(_sorted_unique_items(fields, payload["items"]), start=1):
                raw = dict(zip(fields, item, strict=False))
                if _period_key(raw.get("end_date")) != _period_key(period) or not _is_a_share(raw.get("symbol")):
                    continue
                output = _normalize_snapshot_row(
                    schema=schema,
                    fund_id=fund_id,
                    fund=fund,
                    raw=raw,
                    source_file=record["raw_json"],
                    source_row_number=source_row_number,
                    period=period,
                )
                handle.write(_canonical_json(output) + "\n")
                row_count += 1
        handle.flush()
        os.fsync(handle.fileno())
    try:
        _ndjson_to_parquet(ndjson_path, snapshot_path, schema, row_count)
    finally:
        ndjson_path.unlink(missing_ok=True)
    return row_count


def _write_coverage(
    *,
    coverage_path: Path,
    universe: list[dict[str, Any]],
    records: dict[str, dict[str, Any]],
    universe_metadata: dict[str, Any],
    period: str = Q2_PERIOD,
) -> Counter[str]:
    coverage_path.parent.mkdir(parents=True, exist_ok=True)
    counts: Counter[str] = Counter()
    exclusion_counts_json = _canonical_json(universe_metadata["exclusion_counts"])
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", delete=False, dir=coverage_path.parent) as handle:
        ndjson_path = Path(handle.name)
        for fund in universe:
            fund_id = str(fund["ts_code"])
            record = records.get(fund_id, {})
            status = str(record.get("coverage_status") or "NOT_AVAILABLE")
            counts[status] += 1
            row = {
                "fund_share_code": fund_id,
                "fund_name": fund.get("name"),
                "fund_company": fund.get("management"),
                "fund_type": fund.get("fund_type"),
                "fund_status": fund.get("status"),
                "found_date": _date_or_none(fund.get("found_date")),
                "due_date": _date_or_none(fund.get("due_date")),
                "list_date": _date_or_none(fund.get("list_date")),
                "delist_date": _date_or_none(fund.get("delist_date")),
                "invest_type": fund.get("invest_type"),
                "fund_market": fund.get("market"),
                "universe_source": fund.get("universe_source"),
                "eligibility_reason": fund.get("eligibility_reason"),
                "eligibility_override_reason": fund.get("eligibility_override_reason"),
                "universe_eligible_count": universe_metadata["eligible_count"],
                "universe_excluded_count": universe_metadata["excluded_count"],
                "universe_exclusion_counts_json": exclusion_counts_json,
                "report_period_end": period,
                "coverage_status": status,
                "request_state": record.get("request_state") or "NOT_SEEN",
                "request_mode": record.get("request_mode"),
                "row_count": record.get("row_count") or 0,
                "a_share_row_count": record.get("a_share_row_count") or 0,
                "max_ann_date": record.get("max_ann_date"),
                "payload_hash": record.get("payload_hash"),
                "csv_hash": record.get("csv_hash"),
                "retries": record.get("retries") or 0,
                "error_category": record.get("error_category"),
                "disclosure_confirmed": status in CONFIRMED_COVERAGE,
                "is_confirmed_disclosure": status in CONFIRMED_COVERAGE,
                "release_status": "FETCHED_PARTIAL",
                "coverage_as_of": _now_utc(),
            }
            handle.write(_canonical_json(row) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    try:
        _ndjson_to_parquet(ndjson_path, coverage_path, COVERAGE_SCHEMA, len(universe))
    finally:
        ndjson_path.unlink(missing_ok=True)
    return counts


def _normalize_snapshot_row(
    *,
    schema: tuple[tuple[str, str], ...],
    fund_id: str,
    fund: dict[str, Any],
    raw: dict[str, Any],
    source_file: str,
    source_row_number: int,
    period: str = Q2_PERIOD,
) -> dict[str, Any]:
    shares = _float_or_none(raw.get("amount"))
    market_value = _float_or_none(raw.get("mkv"))
    period_price = market_value / shares if market_value is not None and shares not in (None, 0.0) else None
    values = {
        "fund_share_code": fund_id,
        "stock_code": _string_or_none(raw.get("symbol"), upper=True),
        "report_period_end": period,
        "announcement_date": _date_or_none(raw.get("ann_date")),
        "asset_type": "Stock",
        "asset_category": "Ashare",
        "shares": shares,
        "market_value": market_value,
        "stock_mkv_ratio": _float_or_none(raw.get("stk_mkv_ratio")),
        "stock_float_ratio": _float_or_none(raw.get("stk_float_ratio")),
        "period_price": period_price,
        "period_price_source": "tushare_fund_portfolio_market_value_div_shares" if period_price is not None else None,
        "fund_name": fund.get("name"),
        "fund_company": fund.get("management"),
        "fund_type": fund.get("fund_type"),
        "provider": "tushare",
        "source_rank": "paid",
        "confidence": "provisional",
        "source_file": source_file,
        "source_row_number": source_row_number,
    }
    return {name: values.get(name) for name, _ in schema}


def _snapshot_schema(schema_db: str | Path | None, schema_table: str) -> tuple[tuple[tuple[str, str], ...], str]:
    if schema_db is None:
        return LEGACY_SNAPSHOT_SCHEMA, "builtin_legacy_snapshot_contract"
    path = Path(schema_db).expanduser().resolve()
    if not path.is_file():
        return LEGACY_SNAPSHOT_SCHEMA, "builtin_legacy_snapshot_contract"
    try:
        with duckdb.connect(str(path), read_only=True) as conn:
            described = _describe_relation(conn, schema_table)
            if described:
                return described, f"{path}:{schema_table}"
            v2 = _describe_relation(conn, "core.fact_share_stock_disclosure")
            if v2:
                type_by_name = {name: data_type for name, data_type in v2}
                return tuple((name, type_by_name.get(name, data_type)) for name, data_type in LEGACY_SNAPSHOT_SCHEMA), (
                    f"{path}:core.fact_share_stock_disclosure_fallback"
                )
    except duckdb.Error:
        pass
    return LEGACY_SNAPSHOT_SCHEMA, "builtin_legacy_snapshot_contract"


def _describe_relation(conn: duckdb.DuckDBPyConnection, relation: str) -> tuple[tuple[str, str], ...]:
    identifier = _relation_identifier(relation)
    try:
        return tuple((str(row[0]), str(row[1])) for row in conn.execute(f"DESCRIBE {identifier}").fetchall())
    except duckdb.Error:
        return ()


def _ndjson_to_parquet(
    ndjson_path: Path,
    output_path: Path,
    schema: tuple[tuple[str, str], ...],
    row_count: int,
) -> None:
    temp_path = output_path.with_name(f"{output_path.name}.{os.getpid()}.tmp.parquet")
    temp_path.unlink(missing_ok=True)
    try:
        with duckdb.connect(":memory:") as conn:
            select_columns = ", ".join(
                f"CAST({_quote_identifier(name)} AS {data_type}) AS {_quote_identifier(name)}" for name, data_type in schema
            )
            if row_count:
                source = f"read_json_auto({_sql_literal(ndjson_path.resolve())}, format = 'newline_delimited')"
                query = f"SELECT {select_columns} FROM {source}"
            else:
                query = "SELECT " + ", ".join(
                    f"CAST(NULL AS {data_type}) AS {_quote_identifier(name)}" for name, data_type in schema
                ) + " WHERE FALSE"
            conn.execute(f"COPY ({query}) TO {_sql_literal(temp_path.resolve())} (FORMAT PARQUET, COMPRESSION ZSTD)")
        os.replace(temp_path, output_path)
    finally:
        temp_path.unlink(missing_ok=True)


def _valid_resumed_raw(record: dict[str, Any], fund_dir: Path) -> bool:
    if record.get("coverage_status") not in CONFIRMED_COVERAGE:
        return False
    try:
        json_path = Path(str(record["raw_json"])).resolve()
        csv_path = Path(str(record["raw_csv"])).resolve()
        if (json_path.parent != fund_dir.resolve() or csv_path.parent != fund_dir.resolve()
                or not json_path.is_file() or not csv_path.is_file()):
            return False
        payload = _read_raw_json(record)
        if _payload_hash(payload["fields"], payload["items"]) != record.get("payload_hash"):
            return False
        return _sha256_bytes(csv_path.read_bytes()) == record.get("csv_hash")
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _read_raw_json(record: dict[str, Any]) -> dict[str, Any]:
    with Path(str(record["raw_json"])).open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload.get("fields"), list) or not isinstance(payload.get("items"), list):
        raise ValueError("raw payload has no fields/items")
    return payload


def _write_raw_pair(
    fund_dir: Path,
    fund_id: str,
    fields: list[str],
    items: list[list[Any]],
    source: str,
    period: str,
) -> dict[str, str]:
    fund_dir.mkdir(parents=True, exist_ok=True)
    normalized_fields = [str(field) for field in fields]
    normalized_items = _sorted_unique_items(normalized_fields, items)
    payload_hash = _payload_hash(normalized_fields, normalized_items)
    json_path = fund_dir / f"{_safe_name(fund_id)}.json"
    csv_path = fund_dir / f"{_safe_name(fund_id)}.csv"
    payload = {
        "api_name": "fund_portfolio",
        "period": period,
        "fund_id": fund_id,
        "source": source,
        "fields": normalized_fields,
        "items": normalized_items,
        "payload_hash": payload_hash,
    }
    _write_json_atomic(json_path, payload)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(normalized_fields)
    writer.writerows([["" if value is None else value for value in item] for item in normalized_items])
    csv_bytes = buffer.getvalue().encode("utf-8")
    _write_bytes_atomic(csv_path, csv_bytes)
    return {
        "json": str(json_path.resolve()),
        "csv": str(csv_path.resolve()),
        "payload_hash": payload_hash,
        "csv_hash": _sha256_bytes(csv_bytes),
    }


def _call_with_retry(
    *,
    token: str,
    api_name: str,
    params: dict[str, Any],
    fields: tuple[str, ...],
    limiter: GlobalRateLimiter,
    retries: int,
    backoff_seconds: float,
    timeout_seconds: float,
) -> tuple[list[str], list[list[Any]], int]:
    for attempt in range(retries + 1):
        try:
            result_fields, items = _tushare_call(token, api_name, params, fields, limiter, timeout_seconds)
            return result_fields, items, attempt
        except TushareRequestError as exc:
            if attempt == retries:
                exc.retries = attempt
                raise exc
            delay = max(0.0, backoff_seconds) * (2**attempt)
            if exc.category == "RATE_LIMIT":
                delay = max(delay, DEFAULT_MIN_INTERVAL_SECONDS * 2)
            if delay:
                time.sleep(delay)
    raise AssertionError("retry loop unexpectedly exited")


def _tushare_call(
    token: str,
    api_name: str,
    params: dict[str, Any],
    fields: tuple[str, ...],
    limiter: GlobalRateLimiter,
    timeout_seconds: float,
) -> tuple[list[str], list[list[Any]]]:
    limiter.wait()
    body = json.dumps({"api_name": api_name, "token": token, "params": params, "fields": ",".join(fields)}).encode("utf-8")
    request = Request(TUSHARE_API_URL, data=body, headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            decoded = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise TushareRequestError("RATE_LIMIT" if exc.code == 429 else "HTTP_ERROR") from exc
    except URLError as exc:
        raise TushareRequestError("NETWORK_ERROR") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TushareRequestError("INVALID_RESPONSE") from exc
    if not isinstance(decoded, dict):
        raise TushareRequestError("INVALID_RESPONSE")
    if decoded.get("code") not in (0, None):
        message = str(decoded.get("msg") or "").lower()
        category = "RATE_LIMIT" if any(term in message for term in ("rate", "limit", "频率", "次数")) else "PROVIDER_ERROR"
        raise TushareRequestError(category)
    data = decoded.get("data") or {}
    if not isinstance(data, dict):
        raise TushareRequestError("INVALID_RESPONSE")
    response_fields = data.get("fields") or []
    items = data.get("items") or []
    if not isinstance(response_fields, list) or not isinstance(items, list) or not all(isinstance(item, list) for item in items):
        raise TushareRequestError("INVALID_RESPONSE")
    return [str(field) for field in response_fields], items


def _rows_as_dicts(fields: list[str], items: list[list[Any]]) -> list[dict[str, Any]]:
    return [{field: item[index] if index < len(item) else None for index, field in enumerate(fields)} for item in items]


def _sorted_unique_items(fields: list[str], items: list[list[Any]]) -> list[list[Any]]:
    seen: set[str] = set()
    unique: list[list[Any]] = []
    for item in items:
        normalized = list(item[: len(fields)]) + [None] * max(0, len(fields) - len(item))
        row_hash = _sha256_text(_canonical_json(dict(zip(fields, normalized, strict=False))))
        if row_hash not in seen:
            seen.add(row_hash)
            unique.append(normalized)
    return sorted(
        unique,
        key=lambda item: (
            str(_item_value(fields, item, "ts_code") or ""),
            str(_item_value(fields, item, "ann_date") or ""),
            str(_item_value(fields, item, "end_date") or ""),
            str(_item_value(fields, item, "symbol") or ""),
            _sha256_text(_canonical_json(dict(zip(fields, item, strict=False)))),
        ),
    )


def _item_value(fields: list[str], item: list[Any], key: str) -> Any:
    try:
        return item[fields.index(key)]
    except ValueError:
        return None


def _payload_hash(fields: list[str], items: list[list[Any]]) -> str:
    return _sha256_text(_canonical_json({"fields": fields, "items": _sorted_unique_items(fields, items)}))


def _period_key(value: Any) -> str:
    return re.sub(r"[^0-9]", "", str(value or ""))


def _valid_date_key(value: Any) -> str | None:
    digits = _period_key(value)
    if len(digits) != 8:
        return None
    try:
        datetime.strptime(digits, "%Y%m%d")
    except ValueError:
        return None
    return digits


def _date_or_none(value: Any) -> str | None:
    digits = _valid_date_key(value)
    if digits is None:
        return None
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"


def _max_date(values: Any) -> str | None:
    normalized = sorted(value for value in (_date_or_none(item) for item in values) if value)
    return normalized[-1] if normalized else None


def _is_a_share(value: Any) -> bool:
    return bool(re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", str(value or "").upper()))


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _string_or_none(value: Any, *, upper: bool = False) -> str | None:
    text = str(value).strip() if value is not None else ""
    if not text:
        return None
    return text.upper() if upper else text


def _safe_name(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]+", "_", value).strip("._") or "unknown"


from .dbutil import (  # 8d/8e: centralized in dbutil
    quote_identifier as _quote_identifier,
    quote_qualified_identifier,
    sql_literal as _sql_literal,
)


def _relation_identifier(relation: str) -> str:
    return quote_qualified_identifier(relation, strict=True)


from .timeutil import now_utc as _now_utc  # 8c: centralized in timeutil


from .fileutil import canonical_json_lenient as _canonical_json  # 8a: centralized in fileutil


def _sha256_text(value: str) -> str:
    return _sha256_bytes(value.encode("utf-8"))


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


from .fileutil import write_bytes_atomic as _write_bytes_atomic  # 8g: centralized in fileutil


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    _write_bytes_atomic(path, (_canonical_json(value) + "\n").encode("utf-8"))


def _remove_tree(path: Path) -> None:
    for child in sorted(path.glob("**/*"), reverse=True):
        if child.is_file() or child.is_symlink():
            child.unlink(missing_ok=True)
        elif child.is_dir():
            child.rmdir()
    path.rmdir()
