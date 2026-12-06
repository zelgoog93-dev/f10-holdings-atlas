"""Optional RQData main-shareholder cross-check evidence extractor.

This module is deliberately evidence-only.  It requests RQData's
``get_main_shareholder`` separately for the total-A-share and floating-A-share
scopes, persists raw response snapshots with hashes, and writes normalized
Parquet for comparison work.  It never writes a warehouse, changes a canonical
position, or infers an economic exit from an absent top-ten disclosure.

The provider interface is intentionally small so tests can use an offline fake
provider.  The live RQData import is deferred until the command line entry
point is invoked with a license already present in the child-process
environment.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import math
import os
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

import duckdb

from .periods import FORMAL_PERIODS_ISO


SCHEMA_VERSION = "1.0.0"
RAW_KIND = "institution_rqdata_main_shareholder_raw"
MANIFEST_KIND = "institution_rqdata_main_shareholder_manifest"
COVERAGE_KIND = "institution_rqdata_main_shareholder_coverage"
PROVIDER_NAME = "rqdata.get_main_shareholder"

FORMAL_PERIODS = FORMAL_PERIODS_ISO
FORMAL_MAX_DATE = FORMAL_PERIODS[-1]

# RQData's start_date/end_date are query/info-date bounds.  The provider's
# returned end_date is the report-period cutoff and is validated independently.
DEFAULT_START_DATE = "2022-10-01"
DEFAULT_END_DATE = FORMAL_MAX_DATE


@dataclass(frozen=True)
class DisclosureScope:
    key: str
    is_total: bool
    description: str


SCOPES = (
    DisclosureScope(
        key="TOTAL_A_SHARE",
        is_total=True,
        description="RQData total-A-share main shareholder disclosure scope",
    ),
    DisclosureScope(
        key="FLOATING_A_SHARE",
        is_total=False,
        description="RQData floating-A-share main shareholder disclosure scope",
    ),
)


class MainShareholderProvider(Protocol):
    """The documented portion of RQData used by this evidence extractor."""

    def get_main_shareholder(
        self,
        order_book_ids: str | list[str],
        *,
        start_date: str,
        end_date: str,
        is_total: bool,
        market: str = "cn",
    ) -> Any: ...


_PARQUET_COLUMNS: tuple[tuple[str, str], ...] = (
    ("source_row_id", "VARCHAR"),
    ("source_raw_path", "VARCHAR"),
    ("source_raw_sha256", "VARCHAR"),
    ("provider", "VARCHAR"),
    ("disclosure_scope", "VARCHAR"),
    ("scope_is_total", "BOOLEAN"),
    ("order_book_id", "VARCHAR"),
    ("stock_code", "VARCHAR"),
    ("info_date", "VARCHAR"),
    ("end_date", "VARCHAR"),
    ("report_period_in_formal_grid", "VARCHAR"),
    ("rank", "INTEGER"),
    ("shareholder_name", "VARCHAR"),
    ("shareholder_attr", "VARCHAR"),
    ("shareholder_kind", "VARCHAR"),
    ("shareholder_type", "VARCHAR"),
    ("hold_percent_total", "DOUBLE"),
    ("hold_percent_float", "DOUBLE"),
    ("share_pledge", "DOUBLE"),
    ("share_freeze", "DOUBLE"),
    ("provider_row_json", "VARCHAR"),
)

_COVERAGE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("disclosure_scope", "VARCHAR"),
    ("scope_is_total", "BOOLEAN"),
    ("batch_key", "VARCHAR"),
    ("requested_order_book_ids_json", "VARCHAR"),
    ("request_start_date", "VARCHAR"),
    ("request_end_date", "VARCHAR"),
    ("status", "VARCHAR"),
    ("raw_path", "VARCHAR"),
    ("raw_sha256", "VARCHAR"),
    ("record_count", "INTEGER"),
    ("returned_formal_periods_json", "VARCHAR"),
    ("error_category", "VARCHAR"),
    ("canonical_truth", "BOOLEAN"),
    ("absence_inference_allowed", "BOOLEAN"),
)


@dataclass(frozen=True)
class IdentifierPartition:
    supported: tuple[str, ...]
    unsupported_bj: tuple[str, ...]


def run_rqdata_main_shareholder_crosscheck(
    order_book_ids: Iterable[str],
    output_dir: str | Path,
    provider: MainShareholderProvider,
    *,
    start_date: str = DEFAULT_START_DATE,
    end_date: str = DEFAULT_END_DATE,
    batch_size: int = 20,
    resume: bool = True,
) -> dict[str, Any]:
    """Fetch evidence for both RQData scopes and atomically publish artifacts.

    A response is only considered reusable when its request identity and the
    canonical response hash both validate.  Empty or permission-denied requests
    remain coverage states, not negative holdings evidence.  A single failed
    batch does not block the remaining batches, but the resulting manifest is
    explicitly limited and cannot be treated as canonical truth.
    """

    identifiers = _partition_order_book_ids(order_book_ids)
    if not identifiers.supported and not identifiers.unsupported_bj:
        raise ValueError("at least one RQData order_book_id is required")
    if batch_size < 1 or batch_size > 100:
        raise ValueError("batch_size must be between 1 and 100")
    start = _normalize_request_date(start_date, "start_date")
    end = _normalize_request_date(end_date, "end_date")
    if start > end:
        raise ValueError("start_date must not be later than end_date")
    if end > FORMAL_MAX_DATE:
        raise ValueError(f"end_date must not be later than formal scope maximum {FORMAL_MAX_DATE}")

    destination = Path(output_dir).expanduser().resolve()
    raw_root = destination / "raw"
    destination.mkdir(parents=True, exist_ok=True)
    normalized_by_scope: dict[str, list[dict[str, Any]]] = {scope.key: [] for scope in SCOPES}
    quarantine: list[dict[str, Any]] = []
    coverage: list[dict[str, Any]] = []

    for unsupported_id in identifiers.unsupported_bj:
        unsupported_request = {
            "order_book_ids": [unsupported_id],
            "start_date": start,
            "end_date": end,
            "disclosure_scope": "UNSUPPORTED_ORDER_BOOK_ID",
            "market": "cn",
        }
        coverage.append(
            {
                "disclosure_scope": "UNSUPPORTED_ORDER_BOOK_ID",
                "scope_is_total": None,
                "batch_key": _batch_key(unsupported_request),
                "requested_order_book_ids_json": _canonical_json([unsupported_id]),
                "request_start_date": start,
                "request_end_date": end,
                "status": "UNSUPPORTED_ORDER_BOOK_ID",
                "raw_path": None,
                "raw_sha256": None,
                "record_count": 0,
                "returned_formal_periods_json": _canonical_json([]),
                "error_category": "UNSUPPORTED_ORDER_BOOK_ID",
                "canonical_truth": False,
                "absence_inference_allowed": False,
            }
        )

    for scope in SCOPES:
        for batch in _batches(identifiers.supported, batch_size):
            request = _request_payload(batch, scope, start, end)
            raw_path = raw_root / scope.key.lower() / f"{_batch_key(request)}.json"
            page, resume_problem = _load_reusable_raw(raw_path, request) if resume else (None, None)
            source_status = "REUSED"
            if page is None:
                page, source_status = _fetch_raw_page(provider, request, raw_path, resume_problem)

            raw_sha = _sha256_file(raw_path) if raw_path.exists() else None
            records = page.get("records", []) if isinstance(page, Mapping) else []
            if page.get("status") in {"COMPLETE", "EMPTY_PROVIDER_RESPONSE"}:
                returned_periods: set[str] = set()
                for index, record in enumerate(records):
                    normalized, reason = _normalize_record(record, page, raw_path, index)
                    if reason is not None:
                        quarantine.append(
                            {
                                "source_raw_path": _relative_path(destination, raw_path),
                                "source_raw_sha256": raw_sha,
                                "disclosure_scope": scope.key,
                                "scope_is_total": scope.is_total,
                                "provider_row_json": _canonical_json(record),
                                "quarantine_reason": reason,
                            }
                        )
                        continue
                    assert normalized is not None
                    normalized_by_scope[scope.key].append(normalized)
                    if normalized["report_period_in_formal_grid"] is not None:
                        returned_periods.add(normalized["report_period_in_formal_grid"])
                status = (
                    "COMPLETE" if records else "EMPTY_PROVIDER_RESPONSE"
                )
                error_category = None
            else:
                returned_periods = set()
                status = str(page.get("status", "ERROR"))
                error_category = _text_or_none(page.get("error_category"))

            coverage.append(
                {
                    "disclosure_scope": scope.key,
                    "scope_is_total": scope.is_total,
                    "batch_key": _batch_key(request),
                    "requested_order_book_ids_json": _canonical_json(list(batch)),
                    "request_start_date": start,
                    "request_end_date": end,
                    "status": status if source_status == "REUSED" else f"{source_status}_{status}",
                    "raw_path": _relative_path(destination, raw_path) if raw_path.exists() else None,
                    "raw_sha256": raw_sha,
                    "record_count": len(records),
                    "returned_formal_periods_json": _canonical_json(sorted(returned_periods)),
                    "error_category": error_category,
                    "canonical_truth": False,
                    "absence_inference_allowed": False,
                }
            )

    data_files: dict[str, dict[str, Any]] = {}
    for scope in SCOPES:
        file_path = destination / f"rqdata_main_shareholder_{scope.key.lower()}.parquet"
        _write_parquet_atomic(file_path, normalized_by_scope[scope.key], _PARQUET_COLUMNS)
        data_files[scope.key] = {
            "path": file_path.name,
            "sha256": _sha256_file(file_path),
            "row_count": len(normalized_by_scope[scope.key]),
        }
    quarantine_path = destination / "rqdata_main_shareholder_quarantine.parquet"
    _write_parquet_atomic(quarantine_path, quarantine, _quarantine_columns())
    coverage_path = destination / "rqdata_main_shareholder_coverage.parquet"
    _write_parquet_atomic(coverage_path, coverage, _COVERAGE_COLUMNS)

    failures = [row for row in coverage if _coverage_base_status(row["status"]) not in {"COMPLETE", "EMPTY_PROVIDER_RESPONSE"}]
    empties = [row for row in coverage if _coverage_base_status(row["status"]) == "EMPTY_PROVIDER_RESPONSE"]
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "kind": MANIFEST_KIND,
        "provider": PROVIDER_NAME,
        "status": "COMPLETE" if not failures and not quarantine else "COMPLETE_WITH_LIMITATIONS",
        "canonical_truth": False,
        "absence_inference_allowed": False,
        "economic_exit_inference_allowed": False,
        "requested_order_book_count": len(identifiers.supported) + len(identifiers.unsupported_bj),
        "submitted_order_book_count": len(identifiers.supported),
        "unsupported_order_book_ids": list(identifiers.unsupported_bj),
        "query_info_date_bounds": {"start_date": start, "end_date": end},
        "request_date_bounds": {"start_date": start, "end_date": end},
        "formal_report_periods": list(FORMAL_PERIODS),
        "scope_definitions": [
            {"scope": scope.key, "is_total": scope.is_total, "description": scope.description}
            for scope in SCOPES
        ],
        "data_files": data_files,
        "quarantine_file": {
            "path": quarantine_path.name,
            "sha256": _sha256_file(quarantine_path),
            "row_count": len(quarantine),
        },
        "coverage_file": {
            "path": coverage_path.name,
            "sha256": _sha256_file(coverage_path),
            "row_count": len(coverage),
        },
        "coverage_summary": {
            "failed_or_indeterminate_requests": len(failures),
            "empty_provider_responses": len(empties),
            "quarantined_rows": len(quarantine),
        },
        "notes": [
            "RQData output is cross-check evidence only and never canonical holdings truth.",
            "An empty top-ten response is not evidence of zero position, reduction, or exit.",
            "is_total=True and is_total=False are stored separately and must not be combined.",
            "RQData request dates are info-date query bounds; returned end_date is the report cutoff.",
            "Beijing .BJ identifiers are not sent to RQData; Tushare remains the primary source for them.",
        ],
    }
    manifest_path = destination / "rqdata_main_shareholder_manifest.json"
    _write_json_atomic(manifest_path, manifest)
    return manifest


def _fetch_raw_page(
    provider: MainShareholderProvider,
    request: Mapping[str, Any],
    raw_path: Path,
    resume_problem: str | None,
) -> tuple[dict[str, Any], str]:
    try:
        result = provider.get_main_shareholder(
            list(request["order_book_ids"]),
            start_date=str(request["start_date"]),
            end_date=str(request["end_date"]),
            is_total=bool(request["is_total"]),
            market="cn",
        )
        records = _records_from_provider_result(result)
        page = {
            "schema_version": SCHEMA_VERSION,
            "kind": RAW_KIND,
            "provider": PROVIDER_NAME,
            "request": dict(request),
            "status": "COMPLETE" if records else "EMPTY_PROVIDER_RESPONSE",
            "records": records,
            "records_sha256": _sha256_json(records),
            "resume_problem": resume_problem,
        }
        _write_json_atomic(raw_path, page)
        return page, "FETCHED"
    except Exception as exc:  # Provider exception text can contain sensitive server detail.
        category = _error_category(exc)
        page = {
            "schema_version": SCHEMA_VERSION,
            "kind": RAW_KIND,
            "provider": PROVIDER_NAME,
            "request": dict(request),
            "status": "PERMISSION_DENIED" if category == "PERMISSION_DENIED" else "ERROR",
            "error_category": category,
            "records": [],
            "records_sha256": _sha256_json([]),
            "resume_problem": resume_problem,
        }
        _write_json_atomic(raw_path, page)
        return page, "FETCHED"


def _load_reusable_raw(raw_path: Path, request: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    if not raw_path.is_file():
        return None, None
    try:
        page = _read_json_object(raw_path)
        if page.get("schema_version") != SCHEMA_VERSION or page.get("kind") != RAW_KIND:
            return None, "INVALID_RAW_SCHEMA"
        if page.get("provider") != PROVIDER_NAME or page.get("request") != dict(request):
            return None, "RAW_REQUEST_MISMATCH"
        records = page.get("records")
        if not isinstance(records, list) or page.get("records_sha256") != _sha256_json(records):
            return None, "RAW_RECORD_HASH_MISMATCH"
        if page.get("status") not in {"COMPLETE", "EMPTY_PROVIDER_RESPONSE"}:
            return None, "PRIOR_REQUEST_NOT_COMPLETE"
        return page, None
    except (OSError, ValueError, json.JSONDecodeError):
        return None, "INVALID_RAW_JSON"


def _normalize_record(
    record: Mapping[str, Any],
    page: Mapping[str, Any],
    raw_path: Path,
    index: int,
) -> tuple[dict[str, Any] | None, str | None]:
    order_book_id = _normalize_order_book_id_or_none(record.get("order_book_id"))
    if order_book_id is None:
        return None, "missing_or_invalid_order_book_id"
    info_date = _date_or_none(record.get("info_date"))
    end_date = _date_or_none(record.get("end_date"))
    shareholder_name = _text_or_none(record.get("shareholder_name"))
    if info_date is None:
        return None, "missing_info_date"
    if end_date is None:
        return None, "missing_end_date"
    if end_date not in FORMAL_PERIODS:
        return None, "returned_report_period_outside_formal_grid"
    if shareholder_name is None:
        return None, "missing_shareholder_name"
    request = page["request"]
    if not isinstance(request, Mapping):
        return None, "raw_request_missing"
    if not (str(request["start_date"]) <= info_date <= str(request["end_date"])):
        return None, "provider_info_date_outside_query_bounds"
    if order_book_id not in request.get("order_book_ids", []):
        return None, "provider_order_book_id_outside_request"
    raw_sha = _sha256_file(raw_path)
    return (
        {
            "source_row_id": hashlib.sha256(
                f"{raw_sha}:{index}".encode("utf-8")
            ).hexdigest(),
            "source_raw_path": raw_path.name,
            "source_raw_sha256": raw_sha,
            "provider": PROVIDER_NAME,
            "disclosure_scope": request["disclosure_scope"],
            "scope_is_total": bool(request["is_total"]),
            "order_book_id": order_book_id,
            "stock_code": order_book_id.split(".", 1)[0],
            "info_date": info_date,
            "end_date": end_date,
            "report_period_in_formal_grid": end_date,
            "rank": _int_or_none(record.get("rank")),
            "shareholder_name": shareholder_name,
            "shareholder_attr": _text_or_none(record.get("shareholder_attr")),
            "shareholder_kind": _text_or_none(record.get("shareholder_kind")),
            "shareholder_type": _text_or_none(record.get("shareholder_type")),
            "hold_percent_total": _float_or_none(record.get("hold_percent_total")),
            "hold_percent_float": _float_or_none(record.get("hold_percent_float")),
            "share_pledge": _float_or_none(record.get("share_pledge")),
            "share_freeze": _float_or_none(record.get("share_freeze")),
            "provider_row_json": _canonical_json(record),
        },
        None,
    )


def _request_payload(
    batch: Sequence[str], scope: DisclosureScope, start_date: str, end_date: str
) -> dict[str, Any]:
    return {
        "order_book_ids": list(batch),
        "start_date": start_date,
        "end_date": end_date,
        "is_total": scope.is_total,
        "disclosure_scope": scope.key,
        "market": "cn",
    }


def _batches(values: Sequence[str], size: int) -> Iterable[list[str]]:
    for offset in range(0, len(values), size):
        yield list(values[offset : offset + size])


def _batch_key(request: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(request).encode("utf-8")).hexdigest()


def _records_from_provider_result(result: Any) -> list[dict[str, Any]]:
    """Convert common RQData DataFrame forms without making undocumented assumptions."""

    if result is None:
        return []
    if hasattr(result, "reset_index") and hasattr(result, "to_dict"):
        records = result.reset_index().to_dict(orient="records")
    elif isinstance(result, list):
        records = result
    elif isinstance(result, tuple):
        records = list(result)
    else:
        raise ValueError("unsupported RQData result type")
    output: list[dict[str, Any]] = []
    for item in records:
        if not isinstance(item, Mapping):
            raise ValueError("RQData result contains a non-object record")
        output.append({str(key): _json_safe(value) for key, value in item.items()})
    return output


def _partition_order_book_ids(values: Iterable[str]) -> IdentifierPartition:
    supported: set[str] = set()
    unsupported_bj: set[str] = set()
    for value in values:
        raw = str(value).strip().upper()
        if not raw:
            continue
        if re.fullmatch(r"\d{6}\.BJ", raw):
            unsupported_bj.add(raw)
            continue
        supported.add(_normalize_order_book_id(raw))
    return IdentifierPartition(tuple(sorted(supported)), tuple(sorted(unsupported_bj)))


def _normalize_order_book_id(value: Any) -> str:
    raw = str(value).strip().upper()
    match = re.fullmatch(r"(\d{6})\.(XSHG|XSHE|SH|SZ)", raw)
    if match is None:
        raise ValueError(f"invalid RQData order_book_id: {value!r}")
    code, suffix = match.groups()
    return f"{code}.{ {'XSHG': 'XSHG', 'SH': 'XSHG', 'XSHE': 'XSHE', 'SZ': 'XSHE'}[suffix] }"


def _normalize_order_book_id_or_none(value: Any) -> str | None:
    try:
        if value is None:
            return None
        return _normalize_order_book_id(value)
    except ValueError:
        return None


def _normalize_request_date(value: str, field: str) -> str:
    parsed = _date_or_none(value)
    if parsed is None:
        raise ValueError(f"{field} must be an ISO date")
    return parsed


def _date_or_none(value: Any) -> str | None:
    if value is None or _is_nan(value):
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value).strip()
    if not raw:
        return None
    for candidate in (raw, raw[:10], f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}" if re.fullmatch(r"\d{8}", raw) else ""):
        if not candidate:
            continue
        try:
            return date.fromisoformat(candidate).isoformat()
        except ValueError:
            continue
    return None


def _text_or_none(value: Any) -> str | None:
    if value is None or _is_nan(value):
        return None
    text = str(value).strip()
    return text or None


def _float_or_none(value: Any) -> float | None:
    if value is None or _is_nan(value):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _int_or_none(value: Any) -> int | None:
    number = _float_or_none(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _is_nan(value: Any) -> bool:
    try:
        return bool(math.isnan(value))
    except (TypeError, ValueError):
        return False


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "item"):
        return _json_safe(value.item())
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return str(value)


def _error_category(exc: Exception) -> str:
    text = f"{type(exc).__name__} {exc}".lower()
    if any(token in text for token in ("permission", "permissiondenied", "not entitled", "unauthorized", "forbidden")):
        return "PERMISSION_DENIED"
    if any(token in text for token in ("timeout", "connection", "network", "temporar", "rate limit")):
        return "TRANSIENT_PROVIDER_ERROR"
    return "PROVIDER_ERROR"


def _coverage_base_status(status: str) -> str:
    for prefix in ("REUSED_", "FETCHED_"):
        if status.startswith(prefix):
            return status[len(prefix) :]
    return status


def _quarantine_columns() -> tuple[tuple[str, str], ...]:
    return (
        ("source_raw_path", "VARCHAR"),
        ("source_raw_sha256", "VARCHAR"),
        ("disclosure_scope", "VARCHAR"),
        ("scope_is_total", "BOOLEAN"),
        ("provider_row_json", "VARCHAR"),
        ("quarantine_reason", "VARCHAR"),
    )


from .fileutil import write_parquet_atomic as _fu_write_parquet_atomic  # 8g: centralized in fileutil


def _write_parquet_atomic(path: Path, rows: Sequence[Mapping[str, Any]], columns: Sequence[tuple[str, str]]) -> None:
    _fu_write_parquet_atomic(path, rows, columns, table_name="source", compression="ZSTD")


def _read_json_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("JSON object expected")
    return value


from .fileutil import write_json_atomic as _fu_write_json_atomic  # 8g: centralized in fileutil


def _write_json_atomic(path: Path, value: Mapping[str, Any]) -> None:
    _fu_write_json_atomic(path, value, pretty=False, fsync=False)


from .fileutil import canonical_json as _fc_canonical_json  # 8a: centralized in fileutil
from .fileutil import sha256_file as _sha256_file, sha256_json as _fc_sha256_json


def _canonical_json(value: Any) -> str:
    return _fc_canonical_json(_json_safe(value))


def _sha256_json(value: Any) -> str:
    return _fc_sha256_json(_json_safe(value))


def _relative_path(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


class _LiveRqdataProvider:
    def __init__(self, rqdatac_module: Any | None = None) -> None:
        license_value = os.environ.get("RQDATA_LICENSE")
        if not license_value:
            raise RuntimeError("RQDATA_LICENSE is required in the child-process environment")
        if rqdatac_module is None:
            try:
                import rqdatac as imported_rqdatac  # type: ignore[import-not-found]
            except ImportError:
                raise RuntimeError("rqdatac is not installed in the selected Python environment") from None
            rqdatac_module = imported_rqdatac
        try:
            # rqdatac 3.5.2 does not read RQDATA_LICENSE automatically.  Suppress
            # init output so provider diagnostics cannot accidentally disclose it.
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rqdatac_module.init("license", license_value)
        except Exception:
            raise RuntimeError("RQData license initialization failed") from None
        finally:
            license_value = None
        self._rqdatac = rqdatac_module

    def get_main_shareholder(
        self,
        order_book_ids: str | list[str],
        *,
        start_date: str,
        end_date: str,
        is_total: bool,
        market: str = "cn",
    ) -> Any:
        return self._rqdatac.get_main_shareholder(
            order_book_ids,
            start_date=start_date,
            end_date=end_date,
            is_total=is_total,
            market=market,
        )


def _read_order_book_ids(path: str | Path) -> list[str]:
    values: list[str] = []
    for raw_line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        first = line.split(",", 1)[0].strip().strip('"')
        if first.lower() in {"order_book_id", "stock_code", "ts_code", "code"}:
            continue
        values.append(first)
    return values


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch RQData main shareholder cross-check evidence")
    parser.add_argument("--stock-list", required=True, help="UTF-8 list of RQData order_book_ids")
    parser.add_argument("--out-dir", required=True, help="Evidence output directory")
    parser.add_argument("--start-date", default=DEFAULT_START_DATE)
    parser.add_argument("--end-date", default=DEFAULT_END_DATE)
    parser.add_argument("--batch-size", type=int, default=20)
    parser.add_argument("--no-resume", action="store_true")
    args = parser.parse_args(argv)
    manifest = run_rqdata_main_shareholder_crosscheck(
        _read_order_book_ids(args.stock_list),
        args.out_dir,
        _LiveRqdataProvider(),
        start_date=args.start_date,
        end_date=args.end_date,
        batch_size=args.batch_size,
        resume=not args.no_resume,
    )
    print(json.dumps({"status": manifest["status"], "output_dir": str(Path(args.out_dir).resolve())}, ensure_ascii=False))
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through the secure launcher.
    raise SystemExit(main())
