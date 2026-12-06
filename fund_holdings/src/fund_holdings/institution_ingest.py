"""Offline normalization for Institution V2.2 Tushare holder evidence.

The Rust fetcher owns network acquisition and request ledgers. This module
verifies those files, applies the P1 taxonomy fail-closed, and writes typed
Parquet artifacts. It never creates or writes a DuckDB database.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import shutil
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from .holder_names import normalize_holder_name as _canonical_normalize_holder_name
from .institutions import (
    AliasRegistry,
    IdentityContext,
    InstitutionSubtype,
    InstitutionTopClass,
    PartyRole,
    RegistryMatch,
    RoleAssignment,
    build_public_fund_identity,
    classify_holder_name,
    load_alias_registry,
)
from .periods import FORMAL_PERIODS_COMPACT, FORMAL_QUARTER_LABELS


RAW_SCHEMA_VERSION = "1.0.0"
RAW_KIND = "institution_holder_tushare_raw_page"
LEDGER_KIND = "institution_holder_tushare_fetch_ledger"
OUT_OF_GRID_KIND = "institution_holder_tushare_out_of_grid_evidence"
ENDPOINTS = ("top10_holders", "top10_floatholders")
# Derived alias of the single period-grid authority (periods.py, P1-5).
FORMAL_PERIODS = FORMAL_PERIODS_COMPACT
ANNOUNCEMENT_VERSION_FIELDS = (
    "ann_version",
    "announcement_version",
    "version",
    "update_date",
    "update_time",
)

_ENDPOINT_CONTRACT = {
    "top10_holders": {
        "scope": "COMPANY_TOP10_HOLDERS",
        "family": "COMPANY_TOP10_TOTAL",
        "ratio_field": "hold_ratio",
        "denominator": "TOTAL_SHARE_CAPITAL",
    },
    "top10_floatholders": {
        "scope": "COMPANY_TOP10_FLOAT_HOLDERS",
        "family": "COMPANY_TOP10_FLOAT",
        "ratio_field": "hold_float_ratio",
        "denominator": "FLOATING_SHARE_CAPITAL",
    },
}

# Canonical builder columns are first. Provider originals and audit fields are
# additive so no source semantics are discarded during normalization.
_PARQUET_COLUMNS: tuple[tuple[str, str], ...] = (
    ("report_period_end", "DATE"),
    ("request_period_end", "DATE"),
    ("provider_returned_period_end", "DATE"),
    ("raw_holder_name", "VARCHAR"),
    ("normalized_holder_name", "VARCHAR"),
    ("holder_type", "VARCHAR"),
    ("observed_shares", "DOUBLE"),
    ("reported_ownership_ratio", "DOUBLE"),
    ("ratio_denominator_definition", "VARCHAR"),
    ("announcement_version", "VARCHAR"),
    ("source_row_id", "VARCHAR"),
    ("original_unit", "VARCHAR"),
    ("source_endpoint", "VARCHAR"),
    ("disclosure_scope", "VARCHAR"),
    ("disclosure_scope_family", "VARCHAR"),
    ("pagination_complete", "BOOLEAN"),
    ("request_period_matched", "BOOLEAN"),
    ("latest_valid", "BOOLEAN"),
    ("unit_status", "VARCHAR"),
    ("denominator_status", "VARCHAR"),
    ("institution_class", "VARCHAR"),
    ("institution_subtype", "VARCHAR"),
    ("classification_confidence", "VARCHAR"),
    ("classifier_rule_version", "VARCHAR"),
    ("manual_review_status", "VARCHAR"),
    ("vehicle_id", "VARCHAR"),
    ("entity_id", "VARCHAR"),
    ("manager_id", "VARCHAR"),
    ("manager_name", "VARCHAR"),
    ("public_fund_product_id", "VARCHAR"),
    ("stock_code", "VARCHAR"),
    ("requested_period", "VARCHAR"),
    ("provider_returned_period", "VARCHAR"),
    ("announcement_date", "DATE"),
    ("announcement_version_field", "VARCHAR"),
    ("announcement_version_raw", "VARCHAR"),
    ("announcement_version_key", "VARCHAR"),
    ("announcement_version_source", "VARCHAR"),
    ("holder_name_raw", "VARCHAR"),
    ("holder_name_normalized", "VARCHAR"),
    ("holder_type_raw", "VARCHAR"),
    ("hold_amount_original", "VARCHAR"),
    ("hold_amount_original_unit", "VARCHAR"),
    ("hold_amount", "DOUBLE"),
    ("hold_ratio_original", "VARCHAR"),
    ("hold_ratio_original_unit", "VARCHAR"),
    ("hold_ratio", "DOUBLE"),
    ("hold_ratio_denominator", "VARCHAR"),
    ("hold_float_ratio_original", "VARCHAR"),
    ("hold_float_ratio_original_unit", "VARCHAR"),
    ("hold_float_ratio", "DOUBLE"),
    ("hold_float_ratio_denominator", "VARCHAR"),
    ("hold_change_original", "VARCHAR"),
    ("hold_change", "DOUBLE"),
    ("provider_row_json", "VARCHAR"),
    ("source_page_path", "VARCHAR"),
    ("source_page_response_sha256", "VARCHAR"),
    ("source_page_file_sha256", "VARCHAR"),
    ("page_complete", "BOOLEAN"),
    ("fetched_at_utc", "VARCHAR"),
    ("classification_rule_id", "VARCHAR"),
    ("classification_evidence_source", "VARCHAR"),
    ("classification_review_reasons", "VARCHAR"),
    ("quarantine_reason", "VARCHAR"),
)

_COVERAGE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("source_endpoint", "VARCHAR"),
    ("disclosure_scope", "VARCHAR"),
    ("disclosure_scope_family", "VARCHAR"),
    ("stock_code", "VARCHAR"),
    ("requested_period", "VARCHAR"),
    ("provider_returned_period", "VARCHAR"),
    ("status", "VARCHAR"),
    ("pagination_complete", "BOOLEAN"),
    ("request_period_matched", "BOOLEAN"),
    ("latest_valid", "BOOLEAN"),
    ("unit_status", "VARCHAR"),
    ("denominator_status", "VARCHAR"),
    ("row_count", "BIGINT"),
    ("ledger_path", "VARCHAR"),
    ("ledger_sha256", "VARCHAR"),
)

_PARQUET_WRITE_BATCH_ROWS = 1_024
_ARROW_TYPES = {
    "VARCHAR": pa.string(),
    "DOUBLE": pa.float64(),
    "BOOLEAN": pa.bool_(),
    "BIGINT": pa.int64(),
    "DATE": pa.date32(),
}


def normalize_institution_holder_raw(
    raw_root: str | Path,
    output_dir: str | Path,
    *,
    expected_stock_codes: Iterable[str] | None = None,
    expected_periods: Iterable[str] | None = None,
    public_fund_reference: (
        str
        | Path
        | Mapping[str, Mapping[str, Any] | str]
        | Iterable[Mapping[str, Any]]
        | None
    ) = None,
    registry_matches: Mapping[str, RegistryMatch] | None = None,
    alias_registry: AliasRegistry | str | Path | None = None,
) -> dict[str, Any]:
    """Normalize verified raw ledgers to builder-ready and review Parquet.

    Public-fund reference matching, registry matching, and alias matching are
    exact only. Unknown classifications and count-eligible classifications
    without a P1 vehicle identity remain review evidence and are not written to
    the builder-ready endpoint files.
    """

    root = Path(raw_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    manifest_stock_scope, manifest_period_scope = _fetch_manifest_scope(root)
    stock_scope = (
        _normalized_scope(expected_stock_codes, _normalize_stock_code)
        if expected_stock_codes is not None
        else manifest_stock_scope
    )
    period_scope = (
        _normalized_scope(expected_periods, _normalize_period)
        if expected_periods is not None
        else manifest_period_scope
    )
    public_references = _load_public_fund_references(public_fund_reference)
    exact_registry = _normalize_registry_matches(registry_matches)
    aliases = _load_alias_input(alias_registry)

    ledger_states: dict[tuple[str, str, str], dict[str, Any]] = {}
    incomplete_ledgers: list[dict[str, str]] = []
    indeterminate_ledgers: list[dict[str, str]] = []
    raw_errors: list[dict[str, str]] = []
    seen_pairs: set[tuple[str, str, str]] = set()
    ledger_paths = _ledger_paths(root)
    expected_pairs = _expected_pairs(stock_scope, period_scope)

    # A source ledger is the maximum in-memory transaction boundary.  A row
    # that can be canonical has the same endpoint, stock, and requested period
    # as its ledger, so duplicate/version groups cannot cross this boundary.
    with _StagedNormalizationOutputs(destination) as outputs:
        for ledger_path in ledger_paths:
            key_hint = _ledger_key_from_path(root, ledger_path)
            active_key = key_hint
            try:
                ledger = _read_json_object(ledger_path)
                endpoint, stock_code, requested_period = _validate_ledger(ledger, ledger_path)
                active_key = (endpoint, stock_code, requested_period)
                _assert_scope(stock_code, requested_period, stock_scope, period_scope, ledger_path)
                seen_pairs.add(active_key)
                state = _coverage_state(root, ledger_path, ledger, active_key)
                ledger_states[active_key] = state
                status = state["status"]
                complete = state["pagination_complete"]
                if status in {"EMPTY_PROVIDER_RESPONSE", "PERIOD_NOT_RETURNED"} and complete:
                    ledger_rows = _rows_from_complete_ledger(root, ledger_path, ledger)
                    if ledger_rows or state["row_count"] != 0:
                        raise ValueError(
                            f"indeterminate empty-period ledger contains provider rows: {ledger_path}"
                        )
                    indeterminate_ledgers.append(
                        {
                            "endpoint": endpoint,
                            "stock_code": stock_code,
                            "requested_period": requested_period,
                            "status": status,
                        }
                    )
                    continue
                if status != "COMPLETE" or not complete:
                    incomplete_ledgers.append(
                        {
                            "endpoint": endpoint,
                            "stock_code": stock_code,
                            "requested_period": requested_period,
                            "status": status,
                        }
                    )
                    continue

                ledger_rows = _rows_from_complete_ledger(root, ledger_path, ledger)
                outputs.observe_ledger_rows(len(ledger_rows))
                _resolve_ledger_duplicate_and_conflicting_versions(ledger_rows, active_key)
                _update_coverage_observations(state, ledger_rows)
                for row in ledger_rows:
                    _apply_classification(row, public_references, exact_registry, aliases)
                    if row["quarantine_reason"] is None:
                        outputs.append_canonical(endpoint, row)
                    else:
                        outputs.append_quarantine(row)
            except ValueError as exc:
                raw_errors.append({"ledger_path": _relative_path(root, ledger_path), "error": str(exc)})
                if active_key is not None:
                    state = ledger_states.get(active_key) or _missing_coverage_state(active_key)
                    state.update(
                        {
                            "status": "CORRUPT_RAW_INPUT",
                            "pagination_complete": False,
                            "ledger_path": _relative_path(root, ledger_path),
                            "ledger_sha256": _sha256_file(ledger_path) if ledger_path.is_file() else None,
                        }
                    )
                    ledger_states[active_key] = state

        if not ledger_paths:
            raw_errors.append({"ledger_path": "", "error": "no institution fetch ledgers found"})

        for key in expected_pairs:
            if key not in seen_pairs:
                ledger_states.setdefault(key, _missing_coverage_state(key))
                incomplete_ledgers.append(
                    {
                        "endpoint": key[0],
                        "stock_code": key[1],
                        "requested_period": key[2],
                        "status": "MISSING_LEDGER",
                    }
                )

        out_of_grid_count, out_of_grid_errors = _stream_out_of_grid_evidence(
            root,
            lambda row: _classify_and_quarantine(
                row, outputs, public_references, exact_registry, aliases
            ),
        )
        raw_errors.extend(out_of_grid_errors)

        coverage_rows = _build_coverage_rows(ledger_states, expected_pairs)
        for coverage_row in coverage_rows:
            outputs.append_coverage(coverage_row)
        outputs.close_writers()

        status = _normalization_status(
            raw_errors,
            incomplete_ledgers,
            indeterminate_ledgers,
            outputs.quarantine_row_count,
        )
        normalized_files = outputs.normalized_files()
        coverage_file = outputs.coverage_file()
        quarantine_file = outputs.quarantine_file()
        manifest = {
            "schema_version": "2.0.0",
            "kind": "institution_holder_normalization_manifest",
            "status": status,
            "source_root": str(root),
            "builder_normalized_dir": ".",
            "canonical_ready_dir": "canonical",
            "expected_stock_codes": sorted(stock_scope) if stock_scope is not None else None,
            "expected_periods": sorted(period_scope) if period_scope is not None else None,
            "normalized_files": normalized_files,
            "coverage_file": coverage_file,
            "quarantine_file": quarantine_file,
            "empty_provider_responses": [
                value for value in indeterminate_ledgers if value["status"] == "EMPTY_PROVIDER_RESPONSE"
            ],
            "indeterminate_periods": indeterminate_ledgers,
            "incomplete_ledgers": incomplete_ledgers,
            "out_of_grid_row_count": out_of_grid_count,
            "raw_errors": raw_errors,
            "streaming_metrics": outputs.streaming_metrics(),
        }
        outputs.stage_manifest(manifest)
        outputs.publish()
        return manifest


def normalize_holder_name(value: str | None) -> str | None:
    """Expose the canonical normalization (P1-5) used by classification."""

    normalized = _canonical_normalize_holder_name(value)
    return normalized or None


def _ledger_paths(root: Path) -> list[Path]:
    paths: list[Path] = []
    for endpoint in ENDPOINTS:
        paths.extend((root / "ledger" / endpoint).glob("*/*.json"))
    return sorted(path for path in paths if path.is_file())


def _fetch_manifest_scope(root: Path) -> tuple[set[str] | None, set[str] | None]:
    path = root / "institution_holder_fetch_manifest.json"
    if not path.is_file():
        return None, None
    manifest = _read_json_object(path)
    if manifest.get("kind") != "institution_holder_tushare_fetch_manifest":
        raise ValueError(f"unsupported institution fetch manifest: {path}")
    source = manifest.get("input")
    if not isinstance(source, Mapping):
        raise ValueError(f"institution fetch manifest input is invalid: {path}")
    stocks = source.get("stock_codes")
    periods = source.get("periods")
    if not isinstance(stocks, list) or not isinstance(periods, list):
        raise ValueError(f"institution fetch manifest scope is invalid: {path}")
    return (
        _normalized_scope((str(value) for value in stocks), _normalize_stock_code),
        _normalized_scope((str(value) for value in periods), _normalize_period),
    )


def _ledger_key_from_path(root: Path, path: Path) -> tuple[str, str, str] | None:
    try:
        relative = path.resolve().relative_to(root)
    except ValueError:
        return None
    parts = relative.parts
    if len(parts) != 4 or parts[0] != "ledger" or parts[1] not in ENDPOINTS:
        return None
    try:
        period = _normalize_period(parts[2])
        stock = _normalize_stock_code(Path(parts[3]).stem.replace("_", "."))
    except ValueError:
        return None
    return parts[1], stock, period


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid JSON: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"JSON object expected: {path}")
    return value


def _validate_ledger(ledger: Mapping[str, Any], path: Path) -> tuple[str, str, str]:
    if ledger.get("schema_version") != RAW_SCHEMA_VERSION or ledger.get("kind") != LEDGER_KIND:
        raise ValueError(f"unsupported institution fetch ledger: {path}")
    endpoint = _required_text(ledger, "endpoint", path)
    if endpoint not in ENDPOINTS:
        raise ValueError(f"unsupported endpoint in ledger: {path}")
    stock_code = _normalize_stock_code(_required_text(ledger, "stock_code", path))
    requested_period = _normalize_period(_required_text(ledger, "requested_period", path))
    pages = ledger.get("pages")
    if not isinstance(pages, list):
        raise ValueError(f"ledger pages must be a list: {path}")
    return endpoint, stock_code, requested_period


def _assert_scope(
    stock_code: str,
    requested_period: str,
    stock_scope: set[str] | None,
    period_scope: set[str] | None,
    path: Path,
) -> None:
    if stock_scope is not None and stock_code not in stock_scope:
        raise ValueError(f"ledger stock is outside expected scope: {path}")
    if period_scope is not None and requested_period not in period_scope:
        raise ValueError(f"ledger period is outside expected scope: {path}")


def _coverage_state(
    root: Path,
    ledger_path: Path,
    ledger: Mapping[str, Any],
    key: tuple[str, str, str],
) -> dict[str, Any]:
    pages = ledger["pages"]
    provider_periods = ledger.get("provider_returned_periods")
    if not isinstance(provider_periods, list):
        provider_periods = []
    row_count = ledger.get("raw_row_count")
    if not isinstance(row_count, int) or row_count < 0:
        row_count = sum(
            page.get("row_count", 0)
            for page in pages
            if isinstance(page, Mapping) and isinstance(page.get("row_count"), int)
        )
    return {
        "endpoint": key[0],
        "stock_code": key[1],
        "requested_period": key[2],
        "status": _required_text(ledger, "status", ledger_path),
        "pagination_complete": ledger.get("pagination_complete") is True,
        "provider_returned_periods": sorted(
            {_normalize_period_or_none(_text_or_none(value)) for value in provider_periods}
            - {None}
        ),
        "row_count": row_count,
        "ledger_path": _relative_path(root, ledger_path),
        "ledger_sha256": _sha256_file(ledger_path),
        "all_request_period_matched": True,
        "has_unresolved_version_conflict": False,
        "unit_statuses": set(),
        "denominator_statuses": set(),
    }


def _missing_coverage_state(key: tuple[str, str, str]) -> dict[str, Any]:
    endpoint, stock_code, period = key
    safe_stock = stock_code.replace(".", "_")
    return {
        "endpoint": endpoint,
        "stock_code": stock_code,
        "requested_period": period,
        "status": "MISSING_LEDGER",
        "pagination_complete": False,
        "provider_returned_periods": [],
        "row_count": 0,
        "ledger_path": f"ledger/{endpoint}/{period}/{safe_stock}.json",
        "ledger_sha256": None,
        "all_request_period_matched": False,
        "has_unresolved_version_conflict": False,
        "unit_statuses": set(),
        "denominator_statuses": set(),
    }


def _rows_from_complete_ledger(
    root: Path,
    ledger_path: Path,
    ledger: Mapping[str, Any],
) -> list[dict[str, Any]]:
    endpoint = _required_text(ledger, "endpoint", ledger_path)
    stock_code = _normalize_stock_code(_required_text(ledger, "stock_code", ledger_path))
    requested_period = _normalize_period(_required_text(ledger, "requested_period", ledger_path))
    pages = ledger["pages"]
    output: list[dict[str, Any]] = []
    for page_index, page_entry in enumerate(pages):
        if not isinstance(page_entry, Mapping):
            raise ValueError(f"ledger page {page_index} is invalid: {ledger_path}")
        raw_relative = _required_text(page_entry, "raw_path", ledger_path)
        raw_path = _safe_child_path(root, raw_relative)
        raw = _read_json_object(raw_path)
        _validate_raw_page(raw, raw_path, endpoint, stock_code, requested_period, page_entry)
        fields, items = _provider_fields_and_items(raw, raw_path)
        provenance = raw.get("source_range_rows")
        if raw.get("acquisition_mode") == "range_partition":
            if not isinstance(provenance, list) or len(provenance) != len(items):
                raise ValueError(f"range-partition provenance is invalid: {raw_path}")
        else:
            provenance = None
        for source_index, item in enumerate(items):
            source = _source_row(fields, item, raw_path)
            row = _normalize_source_row(
                endpoint=endpoint,
                stock_code=stock_code,
                requested_period=requested_period,
                raw_relative=raw_relative,
                raw_path=raw_path,
                raw=raw,
                source=source,
                source_index=source_index,
            )
            if provenance is not None:
                provenance_entry = provenance[source_index]
                if not isinstance(provenance_entry, Mapping):
                    raise ValueError(f"range-partition provenance row is invalid: {raw_path}")
                source_hash = _required_text(
                    provenance_entry, "source_range_response_sha256", raw_path
                )
                original_index = provenance_entry.get("source_row_index")
                if not re.fullmatch(r"[0-9a-f]{64}", source_hash) or not isinstance(
                    original_index, int
                ) or original_index < 0:
                    raise ValueError(f"range-partition source identity is invalid: {raw_path}")
                row["source_row_id"] = _source_row_id(source_hash, original_index)
            output.append(row)
    declared_row_count = ledger.get("raw_row_count")
    if not isinstance(declared_row_count, int) or declared_row_count != len(output):
        raise ValueError(f"ledger raw-row count mismatch: {ledger_path}")
    declared_periods = ledger.get("provider_returned_periods")
    if not isinstance(declared_periods, list):
        raise ValueError(f"ledger provider periods must be a list: {ledger_path}")
    normalized_declared = sorted(
        {_normalize_period_or_none(_text_or_none(value)) for value in declared_periods} - {None}
    )
    observed_periods = sorted(
        {row["provider_returned_period"] for row in output if row["provider_returned_period"]}
    )
    if normalized_declared != observed_periods:
        raise ValueError(f"ledger provider-period aggregate mismatch: {ledger_path}")
    return output


def _validate_raw_page(
    raw: Mapping[str, Any],
    raw_path: Path,
    endpoint: str,
    stock_code: str,
    requested_period: str,
    page_entry: Mapping[str, Any],
) -> None:
    if raw.get("schema_version") != RAW_SCHEMA_VERSION or raw.get("kind") != RAW_KIND:
        raise ValueError(f"unsupported raw page: {raw_path}")
    if raw.get("endpoint") != endpoint:
        raise ValueError(f"raw endpoint mismatch: {raw_path}")
    if _normalize_stock_code(_required_text(raw, "requested_stock_code", raw_path)) != stock_code:
        raise ValueError(f"raw stock mismatch: {raw_path}")
    if _normalize_period(_required_text(raw, "requested_period", raw_path)) != requested_period:
        raise ValueError(f"raw requested-period mismatch: {raw_path}")
    response = raw.get("provider_response")
    if not isinstance(response, Mapping):
        raise ValueError(f"raw provider response missing: {raw_path}")
    response_code = response.get("code")
    if isinstance(response_code, bool) or response_code != 0:
        raise ValueError(f"raw provider response code is missing or nonzero: {raw_path}")
    response_hash = _sha256_json(response)
    if raw.get("response_sha256") != response_hash or page_entry.get("response_sha256") != response_hash:
        raise ValueError(f"raw response hash mismatch: {raw_path}")
    if page_entry.get("raw_file_sha256") != _sha256_file(raw_path):
        raise ValueError(f"raw file hash mismatch: {raw_path}")
    pagination = raw.get("pagination")
    if not isinstance(pagination, Mapping) or pagination.get("page_complete") is not True:
        raise ValueError(f"raw page is not complete: {raw_path}")


def _provider_fields_and_items(raw: Mapping[str, Any], path: Path) -> tuple[list[str], list[Any]]:
    response = raw["provider_response"]
    assert isinstance(response, Mapping)
    data = response.get("data")
    if not isinstance(data, Mapping):
        raise ValueError(f"provider data is invalid: {path}")
    fields = data.get("fields")
    items = data.get("items")
    if not isinstance(fields, list) or not all(isinstance(field, str) for field in fields):
        raise ValueError(f"provider fields are invalid: {path}")
    if len(set(fields)) != len(fields):
        raise ValueError(f"provider fields are duplicated: {path}")
    if not isinstance(items, list):
        raise ValueError(f"provider items are invalid: {path}")
    return fields, items


def _source_row(fields: Sequence[str], item: Any, path: Path) -> dict[str, Any]:
    if isinstance(item, Mapping):
        return {str(key): value for key, value in item.items()}
    if isinstance(item, list) and len(item) == len(fields):
        return dict(zip(fields, item, strict=True))
    raise ValueError(f"provider item does not match fields: {path}")


def _normalize_source_row(
    *,
    endpoint: str,
    stock_code: str,
    requested_period: str,
    raw_relative: str,
    raw_path: Path,
    raw: Mapping[str, Any],
    source: Mapping[str, Any],
    source_index: int,
) -> dict[str, Any]:
    contract = _ENDPOINT_CONTRACT[endpoint]
    response_hash = _required_text(raw, "response_sha256", raw_path)
    provider_period = _normalize_period_or_none(_text_or_none(source.get("end_date")))
    announcement_date = _normalize_date_or_none(_text_or_none(source.get("ann_date")))
    holder_name_raw = _text_or_none(source.get("holder_name"))
    version_field, version_raw = _provider_version(source)
    version_source = "PROVIDER_EXPLICIT" if version_field is not None else "RESPONSE_HASH_FALLBACK"
    version_key = version_raw if version_raw is not None else f"response_sha256:{response_hash}"
    amount_original = _text_or_none(source.get("hold_amount"))
    ratio_original = _text_or_none(source.get("hold_ratio"))
    float_ratio_original = _text_or_none(source.get("hold_float_ratio"))
    change_original = _text_or_none(source.get("hold_change"))
    amount = _float_or_none(amount_original)
    ratio = _float_or_none(ratio_original)
    float_ratio = _float_or_none(float_ratio_original)
    hold_change = _float_or_none(change_original)
    reported_ratio = ratio if contract["ratio_field"] == "hold_ratio" else float_ratio

    reasons: list[str] = []
    provider_stock = _text_or_none(source.get("ts_code"))
    if _normalize_stock_code_or_none(provider_stock) != stock_code:
        reasons.append("provider_stock_code_mismatch")
    if provider_period is None:
        reasons.append("missing_provider_returned_period")
    elif provider_period != requested_period:
        reasons.append("provider_period_mismatch")
    if announcement_date is None:
        reasons.append("missing_announcement_date")
    if holder_name_raw is None:
        reasons.append("missing_holder_name")

    unit_status = "CLEAR"
    if amount_original is None:
        reasons.append("missing_hold_amount")
        unit_status = "MISSING"
    elif amount is None:
        reasons.append("invalid_hold_amount")
        unit_status = "INVALID"
    elif amount < 0:
        reasons.append("negative_hold_amount")
        unit_status = "INVALID"

    denominator_status = "CLEAR"
    if ratio_original is not None and ratio is None:
        reasons.append("invalid_hold_ratio")
        denominator_status = "INVALID"
    elif ratio is not None and ratio < 0:
        reasons.append("negative_hold_ratio")
        denominator_status = "INVALID"
    if float_ratio_original is not None and float_ratio is None:
        reasons.append("invalid_hold_float_ratio")
        denominator_status = "INVALID"
    elif float_ratio is not None and float_ratio < 0:
        reasons.append("negative_hold_float_ratio")
        denominator_status = "INVALID"
    if change_original is not None and hold_change is None:
        reasons.append("invalid_hold_change")

    normalized_name = normalize_holder_name(holder_name_raw)
    matched = provider_period == requested_period
    return {
        "report_period_end": _date_value(provider_period),
        "request_period_end": _date_value(requested_period),
        "provider_returned_period_end": _date_value(provider_period),
        "raw_holder_name": holder_name_raw,
        "normalized_holder_name": normalized_name,
        "holder_type": _text_or_none(source.get("holder_type")),
        "observed_shares": amount,
        "reported_ownership_ratio": reported_ratio,
        "ratio_denominator_definition": contract["denominator"],
        "announcement_version": version_raw,
        "source_row_id": _source_row_id(response_hash, source_index),
        "original_unit": "SHARES",
        "source_endpoint": endpoint,
        "disclosure_scope": contract["scope"],
        "disclosure_scope_family": contract["family"],
        "pagination_complete": True,
        "request_period_matched": matched,
        "latest_valid": not reasons,
        "unit_status": unit_status,
        "denominator_status": denominator_status,
        "institution_class": None,
        "institution_subtype": None,
        "classification_confidence": None,
        "classifier_rule_version": None,
        "manual_review_status": "PENDING",
        "vehicle_id": None,
        "entity_id": None,
        "manager_id": None,
        "manager_name": None,
        "public_fund_product_id": None,
        "stock_code": stock_code,
        "requested_period": requested_period,
        "provider_returned_period": provider_period,
        "announcement_date": _date_value(announcement_date),
        "announcement_version_field": version_field,
        "announcement_version_raw": version_raw,
        "announcement_version_key": version_key,
        "announcement_version_source": version_source,
        "holder_name_raw": holder_name_raw,
        "holder_name_normalized": normalized_name,
        "holder_type_raw": _text_or_none(source.get("holder_type")),
        "hold_amount_original": amount_original,
        "hold_amount_original_unit": "SHARES",
        "hold_amount": amount,
        "hold_ratio_original": ratio_original,
        "hold_ratio_original_unit": "PERCENT",
        "hold_ratio": ratio,
        "hold_ratio_denominator": "TOTAL_SHARE_CAPITAL",
        "hold_float_ratio_original": float_ratio_original,
        "hold_float_ratio_original_unit": "PERCENT",
        "hold_float_ratio": float_ratio,
        "hold_float_ratio_denominator": "FLOATING_SHARE_CAPITAL",
        "hold_change_original": change_original,
        "hold_change": hold_change,
        "provider_row_json": json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        "source_page_path": raw_relative.replace("\\", "/"),
        "source_page_response_sha256": response_hash,
        "source_page_file_sha256": _sha256_file(raw_path),
        "page_complete": True,
        "fetched_at_utc": _text_or_none(raw.get("fetched_at_utc")),
        "classification_rule_id": None,
        "classification_evidence_source": None,
        "classification_review_reasons": None,
        "quarantine_reason": ";".join(reasons) if reasons else None,
    }


def _resolve_ledger_duplicate_and_conflicting_versions(
    rows: list[dict[str, Any]],
    ledger_key: tuple[str, str, str],
) -> None:
    """Resolve one complete ledger without permitting cross-ledger groups.

    A canonical candidate must have `request_period_matched=True`, and raw-page
    validation already fixes endpoint and stock to the ledger. Therefore a
    duplicate identity cannot legitimately span a second ledger key. Mismatched
    period rows are already quarantine evidence and deliberately excluded from
    the version comparison.
    """

    endpoint, stock_code, requested_period = ledger_key
    groups: dict[tuple[str, str, str | None, str | None], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["source_endpoint"] != endpoint or row["stock_code"] != stock_code:
            raise ValueError("normalized row escaped its ledger endpoint or stock key")
        if row["requested_period"] != requested_period:
            raise ValueError("normalized row escaped its ledger requested-period key")
        if row["quarantine_reason"] is None:
            groups[
                (
                    endpoint,
                    stock_code,
                    row["provider_returned_period"],
                    row["normalized_holder_name"],
                )
            ].append(row)

    for group in groups.values():
        payload_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in group:
            payload_groups[row["provider_row_json"]].append(row)

        candidates: list[dict[str, Any]] = []
        for duplicates in payload_groups.values():
            duplicates.sort(key=_row_deterministic_key)
            winner, *losers = duplicates
            candidates.append(winner)
            for loser in losers:
                loser["latest_valid"] = False
                _add_reason(loser, "duplicate_source_row_loser")

        if len(candidates) == 1:
            candidates[0]["latest_valid"] = True
            continue

        version_keys = [_comparable_provider_version(row) for row in candidates]
        comparable = all(key is not None for key in version_keys)
        if comparable:
            fields = {key[0] for key in version_keys if key is not None}
            comparable = len(fields) == 1
        if comparable:
            assert all(key is not None for key in version_keys)
            latest_key = max(key[1] for key in version_keys if key is not None)
            latest = [
                row
                for row, key in zip(candidates, version_keys, strict=True)
                if key is not None and key[1] == latest_key
            ]
            comparable = len(latest) == 1
        if comparable:
            winner = latest[0]
            winner["latest_valid"] = True
            for row in candidates:
                if row is not winner:
                    row["latest_valid"] = False
                    _add_reason(row, "superseded_provider_version")
        else:
            for row in candidates:
                row["latest_valid"] = False
                _add_reason(row, "unresolved_latest_version_conflict")


def _resolve_duplicate_and_conflicting_versions(
    rows_by_endpoint: Mapping[str, list[dict[str, Any]]],
) -> None:
    """Compatibility helper for focused callers outside the streaming path."""

    for endpoint, rows in rows_by_endpoint.items():
        partitions: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            partitions[(endpoint, str(row["stock_code"]), str(row["requested_period"]))].append(row)
        for ledger_key, partition in partitions.items():
            _resolve_ledger_duplicate_and_conflicting_versions(partition, ledger_key)


def _row_deterministic_key(row: Mapping[str, Any]) -> tuple[str, str]:
    return str(row.get("source_page_path") or ""), str(row.get("source_row_id") or "")


def _comparable_provider_version(row: Mapping[str, Any]) -> tuple[str, tuple[int, ...]] | None:
    field = _text_or_none(row.get("announcement_version_field"))
    value = _text_or_none(row.get("announcement_version_raw"))
    if field is None or value is None:
        announcement_date = _normalize_date_or_none(_text_or_none(row.get("announcement_date")))
        if announcement_date is None:
            return None
        return "ann_date", (int(announcement_date),)
    if field in {"ann_version", "announcement_version", "version"}:
        if not re.fullmatch(r"\d+(?:\.\d+)*", value.strip()):
            return None
        return field, tuple(int(part) for part in value.strip().split("."))
    if field in {"update_date", "update_time"}:
        digits = re.sub(r"\D", "", value)
        if not digits:
            return None
        return field, (int(digits),)
    return None


def _apply_classification(
    row: dict[str, Any],
    public_references: Mapping[str, Mapping[str, Any]],
    registry_matches: Mapping[str, RegistryMatch],
    alias_registry: AliasRegistry | None,
) -> None:
    raw_name = row.get("raw_holder_name")
    normalized = normalize_holder_name(raw_name)
    reference = public_references.get(normalized or "")
    registry_match = registry_matches.get(normalized or "")
    if reference is not None:
        reference_match = reference["registry_match"]
        if registry_match is None:
            registry_match = reference_match
        elif (
            registry_match.vehicle_identity.vehicle_id != reference_match.vehicle_identity.vehicle_id
            or registry_match.subtype is not reference_match.subtype
        ):
            _add_reason(row, "conflicting_exact_identity_references")

    result = classify_holder_name(
        raw_name,
        as_of=_date_value(row.get("provider_returned_period")),
        alias_registry=alias_registry,
        registry_match=registry_match,
        identity_context=IdentityContext(),
        provider_type=_text_or_none(row.get("holder_type")),
    )
    row.update(
        {
            "normalized_holder_name": result.normalized_holder_name or None,
            "holder_name_normalized": result.normalized_holder_name or None,
            "institution_class": result.top_class.value,
            "institution_subtype": result.subtype.value,
            "classification_confidence": result.confidence.value,
            "classifier_rule_version": result.rule_version,
            "classification_rule_id": result.rule_id,
            "classification_evidence_source": result.evidence_source,
            "vehicle_id": result.vehicle_id,
        }
    )
    review_reasons = (
        result.review_queue_entry.reason_codes if result.review_queue_entry is not None else ()
    )
    row["classification_review_reasons"] = ";".join(review_reasons) or None
    publishable_identity = result.has_publishable_vehicle_identity
    row["manual_review_status"] = (
        "PENDING" if result.manual_review_required or not publishable_identity else "NOT_REQUIRED"
    )

    managers = sorted(
        result.roles_for(PartyRole.MANAGER),
        key=lambda role: (role.party_id or "", role.party_name),
    )
    if len(managers) == 1:
        row["manager_id"] = managers[0].party_id
        row["manager_name"] = managers[0].party_name

    owner_roles = sorted(
        (*result.roles_for(PartyRole.BENEFICIAL_OWNER), *result.roles_for(PartyRole.SPONSOR)),
        key=lambda role: (role.party_id or "", role.party_name),
    )
    exact_owner_ids = {role.party_id for role in owner_roles if role.party_id}
    if len(exact_owner_ids) == 1:
        row["entity_id"] = next(iter(exact_owner_ids))

    if reference is not None:
        row["entity_id"] = reference.get("entity_id") or row["entity_id"]
        row["manager_id"] = reference.get("manager_id") or row["manager_id"]
        row["manager_name"] = reference.get("manager_name") or row["manager_name"]
        row["public_fund_product_id"] = reference["product_id"]
    elif (
        result.top_class is InstitutionTopClass.PUBLIC_FUND
        and result.vehicle_identity is not None
        and result.vehicle_identity.namespace == "PUBLIC_FUND_V21"
    ):
        row["public_fund_product_id"] = result.vehicle_id

    if not result.is_classified:
        _add_reason(row, "unclassified_holder")
    elif not publishable_identity:
        _add_reason(row, "classified_without_required_identity")
    elif result.manual_review_required:
        _add_reason(row, "classification_manual_review_required")


def _load_public_fund_references(
    source: (
        str
        | Path
        | Mapping[str, Mapping[str, Any] | str]
        | Iterable[Mapping[str, Any]]
        | None
    ),
) -> dict[str, dict[str, Any]]:
    rows = _reference_rows(source)
    references: dict[str, dict[str, Any]] = {}
    for row in rows:
        raw_name = _first_text(row, "product_name", "raw_holder_name", "holder_name", "name")
        product_id = _first_text(row, "public_fund_product_id", "product_id")
        if raw_name is None or product_id is None:
            raise ValueError("public-fund reference rows require an exact product name and product_id")
        normalized = normalize_holder_name(raw_name)
        assert normalized is not None
        subtype_text = _first_text(row, "institution_subtype", "subtype")
        subtype = InstitutionSubtype(subtype_text or InstitutionSubtype.OTHER_PUBLIC_FUND.value)
        if subtype not in {
            InstitutionSubtype.ACTIVE_PUBLIC_FUND,
            InstitutionSubtype.INDEX_ETF_PUBLIC_FUND,
            InstitutionSubtype.OTHER_PUBLIC_FUND,
        }:
            raise ValueError(f"public-fund reference has non-public subtype: {subtype.value}")
        share_code = _first_text(row, "representative_share_code", "share_code")
        manager_name = _first_text(row, "manager_name", "fund_manager")
        manager_id = _first_text(row, "manager_id")
        roles = (
            (RoleAssignment(PartyRole.MANAGER, manager_name, manager_id),)
            if manager_name is not None
            else ()
        )
        registry_match = RegistryMatch(
            registry_identifier=product_id,
            canonical_name=raw_name,
            subtype=subtype,
            vehicle_identity=build_public_fund_identity(product_id, share_code),
            roles=roles,
            evidence_source="exact_public_fund_product_reference",
        )
        value = {
            "product_id": product_id,
            "entity_id": _first_text(row, "entity_id"),
            "manager_id": manager_id,
            "manager_name": manager_name,
            "registry_match": registry_match,
        }
        existing = references.get(normalized)
        if existing is not None and existing["product_id"] != product_id:
            raise ValueError(f"ambiguous exact public-fund name reference: {raw_name!r}")
        references[normalized] = value
    return references


def _reference_rows(
    source: (
        str
        | Path
        | Mapping[str, Mapping[str, Any] | str]
        | Iterable[Mapping[str, Any]]
        | None
    ),
) -> list[dict[str, Any]]:
    if source is None:
        return []
    if isinstance(source, (str, Path)):
        path = Path(source).expanduser().resolve()
        if path.suffix.lower() == ".csv":
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                return [dict(row) for row in csv.DictReader(handle)]
        if path.suffix.lower() in {".parquet", ".pq"}:
            with duckdb.connect(":memory:") as connection:
                cursor = connection.execute("SELECT * FROM read_parquet(?)", [str(path)])
                columns = [column[0] for column in cursor.description]
                return [dict(zip(columns, values, strict=True)) for values in cursor.fetchall()]
        raise ValueError(f"unsupported public-fund reference format: {path}")
    if isinstance(source, Mapping):
        if _first_text(source, "product_name", "raw_holder_name", "holder_name", "name") and _first_text(
            source, "public_fund_product_id", "product_id"
        ):
            return [dict(source)]
        rows: list[dict[str, Any]] = []
        for name, value in source.items():
            if isinstance(value, str):
                row = {"product_id": value}
            elif isinstance(value, Mapping):
                row = dict(value)
            else:
                raise ValueError("public-fund reference mapping values must be mappings or product IDs")
            row.setdefault("product_name", name)
            rows.append(row)
        return rows
    rows = []
    for value in source:
        if not isinstance(value, Mapping):
            raise ValueError("public-fund reference iterable values must be mappings")
        rows.append(dict(value))
    return rows


def _normalize_registry_matches(
    registry_matches: Mapping[str, RegistryMatch] | None,
) -> dict[str, RegistryMatch]:
    normalized: dict[str, RegistryMatch] = {}
    for raw_name, match in (registry_matches or {}).items():
        if not isinstance(match, RegistryMatch):
            raise ValueError("registry_matches values must be P1 RegistryMatch objects")
        key = normalize_holder_name(raw_name)
        if key is None:
            raise ValueError("registry_matches keys must not be blank")
        existing = normalized.get(key)
        if existing is not None and existing != match:
            raise ValueError(f"ambiguous exact registry match for {raw_name!r}")
        normalized[key] = match
    return normalized


def _load_alias_input(value: AliasRegistry | str | Path | None) -> AliasRegistry | None:
    if value is None or isinstance(value, AliasRegistry):
        return value
    return load_alias_registry(value)


def _stream_out_of_grid_evidence(
    root: Path,
    row_handler: Any,
) -> tuple[int, list[dict[str, str]]]:
    """Classify and write out-of-grid evidence one row at a time."""

    row_count = 0
    errors: list[dict[str, str]] = []
    for path in sorted((root / "evidence" / "out_of_grid").glob("*/*.json")):
        try:
            evidence = _read_json_object(path)
            if evidence.get("schema_version") != RAW_SCHEMA_VERSION or evidence.get("kind") != OUT_OF_GRID_KIND:
                raise ValueError(f"unsupported out-of-grid evidence: {path}")
            endpoint = _required_text(evidence, "endpoint", path)
            if endpoint not in ENDPOINTS:
                raise ValueError(f"unsupported out-of-grid endpoint: {path}")
            stock_code = _normalize_stock_code(_required_text(evidence, "stock_code", path))
            entries = evidence.get("rows")
            if not isinstance(entries, list):
                raise ValueError(f"out-of-grid rows must be a list: {path}")
            for entry in entries:
                if not isinstance(entry, Mapping) or not isinstance(entry.get("provider_row"), Mapping):
                    raise ValueError(f"invalid out-of-grid row: {path}")
                evidence_source = dict(entry["provider_row"])
                response_hash = _required_text(entry, "source_range_response_sha256", path)
                if not re.fullmatch(r"[0-9a-f]{64}", response_hash):
                    raise ValueError(f"invalid out-of-grid response hash: {path}")
                source_index = entry.get("source_row_index")
                if not isinstance(source_index, int) or source_index < 0:
                    raise ValueError(f"invalid out-of-grid source index: {path}")
                source_relative = _required_text(entry, "source_range_page_path", path)
                source_path = _safe_child_path(root, source_relative)
                raw = _read_json_object(source_path)
                if raw.get("kind") != "institution_holder_tushare_range_raw_page":
                    raise ValueError(f"invalid out-of-grid source page: {source_path}")
                if raw.get("endpoint") != endpoint or _normalize_stock_code(
                    _required_text(raw, "requested_stock_code", source_path)
                ) != stock_code:
                    raise ValueError(f"out-of-grid source scope mismatch: {source_path}")
                response = raw.get("provider_response")
                if not isinstance(response, Mapping) or _sha256_json(response) != response_hash:
                    raise ValueError(f"out-of-grid source response hash mismatch: {source_path}")
                response_code = response.get("code")
                pagination = raw.get("pagination")
                if (
                    isinstance(response_code, bool)
                    or response_code != 0
                    or not isinstance(pagination, Mapping)
                    or pagination.get("page_complete") is not True
                ):
                    raise ValueError(f"out-of-grid source page is incomplete: {source_path}")
                if raw.get("response_sha256") != response_hash:
                    raise ValueError(f"out-of-grid source page hash mismatch: {source_path}")
                fields, items = _provider_fields_and_items(raw, source_path)
                if source_index >= len(items):
                    raise ValueError(f"out-of-grid source index is outside the page: {source_path}")
                source = _source_row(fields, items[source_index], source_path)
                if source != evidence_source:
                    raise ValueError(f"out-of-grid evidence row changed from source: {source_path}")
                provider_period = _normalize_period_or_none(_text_or_none(source.get("end_date")))
                row = _normalize_source_row(
                    endpoint=endpoint,
                    stock_code=stock_code,
                    requested_period=provider_period or FORMAL_PERIODS[0],
                    raw_relative=source_relative,
                    raw_path=source_path,
                    raw=raw,
                    source=source,
                    source_index=source_index,
                )
                row["latest_valid"] = False
                _add_reason(row, "provider_period_outside_requested_grid")
                row_handler(row)
                row_count += 1
        except ValueError as exc:
            errors.append({"ledger_path": _relative_path(root, path), "error": str(exc)})
    return row_count, errors


def _classify_and_quarantine(
    row: dict[str, Any],
    outputs: "_StagedNormalizationOutputs",
    public_references: Mapping[str, Mapping[str, Any]],
    registry_matches: Mapping[str, RegistryMatch],
    alias_registry: AliasRegistry | None,
) -> None:
    _apply_classification(row, public_references, registry_matches, alias_registry)
    outputs.append_quarantine(row)


def _update_coverage_observations(
    state: dict[str, Any],
    rows: Sequence[Mapping[str, Any]],
) -> None:
    """Store only aggregate ledger quality evidence, never provider rows."""

    state["all_request_period_matched"] = all(
        row.get("request_period_matched") is True for row in rows
    )
    state["has_unresolved_version_conflict"] = any(
        "unresolved_latest_version_conflict" in _reason_set(row) for row in rows
    )
    state["unit_statuses"] = {str(row.get("unit_status") or "UNKNOWN") for row in rows}
    state["denominator_statuses"] = {
        str(row.get("denominator_status") or "UNKNOWN") for row in rows
    }


def _build_coverage_rows(
    states: Mapping[tuple[str, str, str], Mapping[str, Any]],
    expected_pairs: set[tuple[str, str, str]],
) -> list[dict[str, Any]]:
    keys = sorted(expected_pairs or set(states))
    output = []
    for key in keys:
        state = states.get(key)
        if state is None:
            continue
        endpoint, stock_code, requested_period = key
        contract = _ENDPOINT_CONTRACT[endpoint]
        provider_periods = state.get("provider_returned_periods")
        if not isinstance(provider_periods, list):
            provider_periods = []
        provider_period = provider_periods[0] if len(provider_periods) == 1 else None
        status = str(state["status"])
        pagination_complete = state.get("pagination_complete") is True
        row_count = int(state.get("row_count") or 0)
        request_matched = (
            status == "COMPLETE"
            and pagination_complete
            and row_count > 0
            and provider_periods == [requested_period]
            and state.get("all_request_period_matched") is True
        )
        unresolved_version = state.get("has_unresolved_version_conflict") is True
        latest_valid = request_matched and not unresolved_version
        unit_status = _aggregate_statuses(state.get("unit_statuses"))
        denominator_status = _aggregate_statuses(state.get("denominator_statuses"))
        if status != "COMPLETE" or not pagination_complete or row_count == 0:
            unit_status = "UNKNOWN"
            denominator_status = "UNKNOWN"
            latest_valid = False
        output.append(
            {
                "source_endpoint": endpoint,
                "disclosure_scope": contract["scope"],
                "disclosure_scope_family": contract["family"],
                "stock_code": stock_code,
                "requested_period": requested_period,
                "provider_returned_period": provider_period,
                "status": status,
                "pagination_complete": pagination_complete,
                "request_period_matched": request_matched,
                "latest_valid": latest_valid,
                "unit_status": unit_status,
                "denominator_status": denominator_status,
                "row_count": row_count,
                "ledger_path": state["ledger_path"],
                "ledger_sha256": state.get("ledger_sha256"),
            }
        )
    return output


def _aggregate_statuses(values: Any) -> str:
    if not isinstance(values, set) or not values:
        return "UNKNOWN"
    return "CLEAR" if values == {"CLEAR"} else "AMBIGUOUS"


def _expected_pairs(
    stock_scope: set[str] | None,
    period_scope: set[str] | None,
) -> set[tuple[str, str, str]]:
    if stock_scope is None or period_scope is None:
        return set()
    return {
        (endpoint, stock_code, requested_period)
        for endpoint in ENDPOINTS
        for stock_code in stock_scope
        for requested_period in period_scope
    }


def _provider_version(source: Mapping[str, Any]) -> tuple[str | None, str | None]:
    for field in ANNOUNCEMENT_VERSION_FIELDS:
        value = _text_or_none(source.get(field))
        if value is not None:
            return field, value
    return None, None


def _normalization_status(
    raw_errors: Sequence[Mapping[str, str]],
    incomplete_ledgers: Sequence[Mapping[str, str]],
    indeterminate_ledgers: Sequence[Mapping[str, str]],
    quarantine: Sequence[Mapping[str, Any]] | int,
) -> str:
    if raw_errors:
        return "CORRUPT_RAW_INPUT"
    if incomplete_ledgers:
        return "INCOMPLETE_RAW_FETCH"
    if indeterminate_ledgers:
        return "INDETERMINATE_EMPTY_PROVIDER_RESPONSES"
    if quarantine:
        return "PASSED_WITH_QUARANTINE"
    return "PASSED"


class _StagedNormalizationOutputs:
    """Bounded Parquet sinks with all-or-nothing publication of output files."""

    def __init__(self, destination: Path, *, batch_rows: int | None = None) -> None:
        if batch_rows is None:
            batch_rows = _PARQUET_WRITE_BATCH_ROWS
        if batch_rows <= 0:
            raise ValueError("batch_rows must be positive")
        self.destination = destination
        self.batch_rows = batch_rows
        self.staging_root = destination.parent / (
            f".{destination.name}.normalization-staging-{uuid4().hex}"
        )
        self.staging_root.mkdir(parents=True, exist_ok=False)
        self._specifications: dict[str, tuple[Path, tuple[tuple[str, str], ...]]] = {
            **{
                endpoint: (Path("canonical") / f"{endpoint}.parquet", _PARQUET_COLUMNS)
                for endpoint in ENDPOINTS
            },
            "quarantine": (Path("institution_holder_quarantine.parquet"), _PARQUET_COLUMNS),
            "coverage": (Path("institution_holder_coverage.parquet"), _COVERAGE_COLUMNS),
        }
        self._writers: dict[str, pq.ParquetWriter] = {}
        self._schemas: dict[str, pa.Schema] = {}
        self._date_columns: dict[str, tuple[str, ...]] = {}
        self._buffers: dict[str, list[dict[str, Any]]] = {}
        self._row_counts: dict[str, int] = {}
        self._peak_buffered_rows = 0
        self._max_ledger_rows_in_memory = 0
        self._closed = False
        self._published = False
        self._manifest_relative = Path("institution_holder_normalization_manifest.json")

        for key, (relative, columns) in self._specifications.items():
            schema = _arrow_schema(columns)
            path = self.staging_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            self._schemas[key] = schema
            self._date_columns[key] = tuple(
                name for name, data_type in columns if data_type == "DATE"
            )
            self._writers[key] = pq.ParquetWriter(path, schema, compression="zstd")
            self._buffers[key] = []
            self._row_counts[key] = 0

    def __enter__(self) -> "_StagedNormalizationOutputs":
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        if not self._published:
            self._close_quietly()
            shutil.rmtree(self.staging_root, ignore_errors=True)

    @property
    def quarantine_row_count(self) -> int:
        return self._row_counts["quarantine"]

    def append_canonical(self, endpoint: str, row: Mapping[str, Any]) -> None:
        if endpoint not in ENDPOINTS:
            raise ValueError(f"unsupported canonical endpoint: {endpoint}")
        self._append(endpoint, row)

    def append_quarantine(self, row: Mapping[str, Any]) -> None:
        self._append("quarantine", row)

    def append_coverage(self, row: Mapping[str, Any]) -> None:
        self._append("coverage", row)

    def observe_ledger_rows(self, row_count: int) -> None:
        self._max_ledger_rows_in_memory = max(self._max_ledger_rows_in_memory, row_count)

    def _append(self, key: str, row: Mapping[str, Any]) -> None:
        if self._closed:
            raise RuntimeError("cannot append after Parquet writers are closed")
        self._buffers[key].append(dict(row))
        self._peak_buffered_rows = max(
            self._peak_buffered_rows,
            sum(len(buffer) for buffer in self._buffers.values()),
        )
        if len(self._buffers[key]) >= self.batch_rows:
            self._flush(key)

    def _flush(self, key: str) -> None:
        rows = self._buffers[key]
        if not rows:
            return
        for row in rows:
            for column in self._date_columns[key]:
                value = row.get(column)
                if isinstance(value, str):
                    row[column] = date.fromisoformat(value)
        table = pa.Table.from_pylist(rows, schema=self._schemas[key])
        self._writers[key].write_table(table, row_group_size=self.batch_rows)
        self._row_counts[key] += len(rows)
        rows.clear()

    def close_writers(self) -> None:
        if self._closed:
            return
        try:
            for key in self._specifications:
                self._flush(key)
            for writer in self._writers.values():
                writer.close()
            self._closed = True
        except Exception:
            self._close_quietly()
            raise

    def _close_quietly(self) -> None:
        if self._closed:
            return
        for writer in self._writers.values():
            try:
                writer.close()
            except Exception:
                pass
        self._closed = True

    def normalized_files(self) -> dict[str, dict[str, Any]]:
        self._require_closed()
        return {
            endpoint: self._file_metadata(endpoint)
            for endpoint in ENDPOINTS
        }

    def coverage_file(self) -> dict[str, Any]:
        self._require_closed()
        return self._file_metadata("coverage")

    def quarantine_file(self) -> dict[str, Any]:
        self._require_closed()
        return self._file_metadata("quarantine")

    def _file_metadata(self, key: str) -> dict[str, Any]:
        relative, _ = self._specifications[key]
        path = self.staging_root / relative
        return {
            "path": relative.as_posix(),
            "sha256": _sha256_file(path),
            "row_count": self._row_counts[key],
        }

    def streaming_metrics(self) -> dict[str, int]:
        return {
            "writer_batch_rows": self.batch_rows,
            "peak_buffered_rows": self._peak_buffered_rows,
            "max_ledger_rows_in_memory": self._max_ledger_rows_in_memory,
            "output_sink_count": len(self._specifications),
        }

    def stage_manifest(self, manifest: Mapping[str, Any]) -> None:
        self._require_closed()
        path = self.staging_root / self._manifest_relative
        path.write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )

    def publish(self) -> None:
        self._require_closed()
        staged_paths = [relative for relative, _ in self._specifications.values()]
        staged_paths.append(self._manifest_relative)
        if any(not (self.staging_root / relative).is_file() for relative in staged_paths):
            raise RuntimeError("normalization staging is incomplete")

        backup_root = self.destination.parent / (
            f".{self.destination.name}.normalization-backup-{uuid4().hex}"
        )
        backups: dict[Path, Path] = {}
        published: list[Path] = []
        try:
            for relative in staged_paths:
                target = self.destination / relative
                if target.exists():
                    backup = backup_root / relative
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(target, backup)
                    backups[target] = backup
            for relative in staged_paths:
                source = self.staging_root / relative
                target = self.destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, target)
                published.append(target)
            self._published = True
        except Exception:
            for target in reversed(published):
                if target.exists():
                    target.unlink()
            for target, backup in backups.items():
                if backup.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(backup, target)
            raise
        finally:
            shutil.rmtree(self.staging_root, ignore_errors=True)
            shutil.rmtree(backup_root, ignore_errors=True)

    def _require_closed(self) -> None:
        if not self._closed:
            raise RuntimeError("Parquet metadata is unavailable before writers close")


def _arrow_schema(columns: Sequence[tuple[str, str]]) -> pa.Schema:
    return pa.schema([pa.field(name, _ARROW_TYPES[data_type], nullable=True) for name, data_type in columns])


from .fileutil import write_parquet_atomic as _fu_write_parquet_atomic  # 8g: centralized in fileutil


def _write_parquet_atomic(
    path: Path,
    rows: Sequence[Mapping[str, Any]],
    columns: Sequence[tuple[str, str]] = _PARQUET_COLUMNS,
) -> None:
    _fu_write_parquet_atomic(path, rows, columns, table_name="normalized", compression=None)


from .fileutil import write_json_atomic as _fu_write_json_atomic  # 8g: centralized in fileutil


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    _fu_write_json_atomic(path, payload, pretty=True, fsync=False)


def _normalized_scope(values: Iterable[str] | None, normalizer: Any) -> set[str] | None:
    if values is None:
        return None
    normalized = {normalizer(str(value)) for value in values}
    if not normalized:
        raise ValueError("expected scope must not be empty")
    return normalized


def _safe_child_path(root: Path, raw_relative: str) -> Path:
    relative = Path(raw_relative)
    if relative.is_absolute():
        raise ValueError("raw page path must be relative")
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("raw page path escapes raw root")
    return path


def _required_text(source: Mapping[str, Any], key: str, path: Path) -> str:
    value = _text_or_none(source.get(key))
    if value is None:
        raise ValueError(f"missing {key}: {path}")
    return value


def _first_text(source: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = _text_or_none(source.get(key))
        if value is not None:
            return value
    return None


def _relative_path(root: Path, path: Path) -> str:
    try:
        return str(path.relative_to(root)).replace("\\", "/")
    except ValueError:
        return str(path)


def _source_row_id(response_hash: str, source_index: int) -> str:
    return hashlib.sha256(f"{response_hash}:{source_index}".encode("ascii")).hexdigest()


from .fileutil import sha256_file as _sha256_file, sha256_json as _sha256_json  # 8a: centralized in fileutil


from .dbutil import sql_literal as _sql_literal  # 8d: centralized in dbutil


def _text_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text.strip() else None


def _float_or_none(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _normalize_stock_code(value: str) -> str:
    normalized = value.strip().upper()
    if not re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", normalized):
        raise ValueError(f"invalid stock code: {value!r}")
    return normalized


def _normalize_stock_code_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return _normalize_stock_code(value)
    except ValueError:
        return None


def _normalize_period(value: str) -> str:
    normalized = value.strip().upper().replace("-", "")
    aliases = dict(zip(FORMAL_QUARTER_LABELS, FORMAL_PERIODS))
    normalized = aliases.get(normalized, normalized)
    if normalized not in FORMAL_PERIODS:
        raise ValueError(f"period is outside the formal 2022Q4-2026Q1 grid: {value!r}")
    return normalized


def _normalize_period_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().replace("-", "")
    if not re.fullmatch(r"\d{8}", normalized):
        return None
    try:
        date.fromisoformat(f"{normalized[:4]}-{normalized[4:6]}-{normalized[6:8]}")
    except ValueError:
        return None
    return normalized


def _normalize_date_or_none(value: str | None) -> str | None:
    return _normalize_period_or_none(value)


def _date_value(value: Any) -> str | None:
    normalized = _normalize_period_or_none(_text_or_none(value))
    if normalized is None:
        return None
    return f"{normalized[:4]}-{normalized[4:6]}-{normalized[6:8]}"


def _add_reason(row: dict[str, Any], reason: str) -> None:
    reasons = list(_reason_set(row))
    if reason not in reasons:
        reasons.append(reason)
    row["quarantine_reason"] = ";".join(reasons)


def _reason_set(row: Mapping[str, Any]) -> tuple[str, ...]:
    value = _text_or_none(row.get("quarantine_reason"))
    return tuple(part for part in (value or "").split(";") if part)
