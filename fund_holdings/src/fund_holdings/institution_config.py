"""Typed configuration for the additive Institution V2.2 sidecar."""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Mapping

from .periods import COMPARISON_BASELINE, FORMAL_MAX_PERIOD_END


INSTITUTION_SCHEMA_VERSION = "2.2.0"
BASE_SCHEMA_VERSION = "2.1.0"
COUNT_UNITS = frozenset({"manager", "vehicle"})


class InstitutionConfigError(ValueError):
    """Raised when the sidecar configuration breaks its release boundary."""


@dataclass(frozen=True, slots=True)
class InstitutionConfig:
    """Resolved paths and release controls for a V2.2 sidecar build."""

    config_path: Path
    base_db: Path
    output_db: Path
    candidate_dir: Path
    raw_dir: Path
    normalized_dir: Path
    reference_dir: Path
    report_dir: Path
    export_dir: Path
    runtime_dir: Path
    published_period_ends: tuple[date, ...]
    comparison_baseline: date
    formal_max_period_end: date
    count_unit_default: str
    expected_base_sha256: str | None
    base_sha256: str
    api_max_page_size: int = 500
    duckdb_memory_limit: str = "16GB"
    duckdb_threads: int = 4
    duckdb_max_temp_directory_size: str = "64GB"

    @property
    def allowed_period_ends(self) -> tuple[date, ...]:
        return (self.comparison_baseline, *self.published_period_ends)

    @classmethod
    def from_any(cls, config: InstitutionConfig | str | Path) -> InstitutionConfig:
        """Accept an already-resolved config or a TOML path (step 8b)."""

        return config if isinstance(config, cls) else load_institution_config(config)


def load_institution_config(path: str | Path) -> InstitutionConfig:
    """Load the V2.2 TOML without changing the V2.1 configuration model."""

    config_path = Path(path).expanduser().resolve()
    if not config_path.is_file():
        raise InstitutionConfigError(f"Institution config does not exist: {config_path}")
    try:
        with config_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise InstitutionConfigError(f"Invalid TOML in {config_path}: {exc}") from exc

    release = _table(raw, "release")
    institution = _table(raw, "institution")
    paths = _table(institution, "paths")
    runtime = _optional_table(institution, "runtime")
    base_dir = config_path.parent

    if _string(institution, "schema_version") != INSTITUTION_SCHEMA_VERSION:
        raise InstitutionConfigError(
            f"institution.schema_version must be {INSTITUTION_SCHEMA_VERSION!r}"
        )
    if institution.get("enabled") is not True:
        raise InstitutionConfigError("institution.enabled must be true")

    comparison_baseline = _date(institution, "comparison_baseline")
    formal_max_period_end = _date(institution, "formal_max_period_end")

    published_periods = tuple(_date_value(value, "release.published_period_ends") for value in _list(release, "published_period_ends"))
    if not published_periods or tuple(sorted(set(published_periods))) != published_periods:
        raise InstitutionConfigError("release.published_period_ends must be unique and ordered")
    # The release boundary is TOML-authoritative (F-03); code validates shape only.
    if comparison_baseline >= published_periods[0]:
        raise InstitutionConfigError("institution.comparison_baseline must precede the first published period")
    if published_periods[-1] != formal_max_period_end:
        raise InstitutionConfigError("release.published_period_ends must end at institution.formal_max_period_end")
    if any(period > formal_max_period_end or period <= comparison_baseline for period in published_periods):
        raise InstitutionConfigError("Institution published periods must lie inside (comparison_baseline, formal_max_period_end]")

    base_db = _path(base_dir, paths, "base_db")
    output_db = _path(base_dir, paths, "output_db")
    candidate_dir = _path(base_dir, paths, "candidate_dir")
    raw_dir = _path(base_dir, paths, "raw_dir")
    normalized_dir = _path(base_dir, paths, "normalized_dir")
    reference_dir = _path(base_dir, paths, "reference_dir")
    report_dir = _path(base_dir, paths, "report_dir")
    export_dir = _path(base_dir, paths, "export_dir")
    runtime_dir = _path(base_dir, paths, "runtime_dir")

    if not base_db.is_file():
        raise InstitutionConfigError(f"institution.paths.base_db does not exist: {base_db}")
    if base_db.suffix.lower() != ".duckdb" or output_db.suffix.lower() != ".duckdb":
        raise InstitutionConfigError("Institution base_db and output_db must be .duckdb files")
    if base_db == output_db:
        raise InstitutionConfigError("Institution output_db must differ from the V2.1 base_db")
    _must_be_within(candidate_dir, output_db.parent, "candidate_dir")
    for field_name, value in (("report_dir", report_dir), ("export_dir", export_dir), ("runtime_dir", runtime_dir)):
        _must_be_within(value, output_db.parent, field_name)

    expected_hash = _optional_sha256(institution.get("base_sha256"), "institution.base_sha256")
    if expected_hash is None:
        expected_hash = _optional_sha256(paths.get("base_sha256"), "institution.paths.base_sha256")
    actual_hash = sha256_file(base_db)
    if expected_hash is not None and actual_hash != expected_hash:
        raise InstitutionConfigError("Configured V2.1 base SHA-256 does not match institution.paths.base_db")

    count_unit_default = _string(institution, "count_unit_default")
    if count_unit_default not in COUNT_UNITS:
        raise InstitutionConfigError("institution.count_unit_default must be manager or vehicle")
    return InstitutionConfig(
        config_path=config_path,
        base_db=base_db,
        output_db=output_db,
        candidate_dir=candidate_dir,
        raw_dir=raw_dir,
        normalized_dir=normalized_dir,
        reference_dir=reference_dir,
        report_dir=report_dir,
        export_dir=export_dir,
        runtime_dir=runtime_dir,
        published_period_ends=published_periods,
        comparison_baseline=comparison_baseline,
        formal_max_period_end=formal_max_period_end,
        count_unit_default=count_unit_default,
        expected_base_sha256=expected_hash,
        base_sha256=actual_hash,
        duckdb_memory_limit=_memory_size(runtime, "duckdb_memory_limit", "16GB"),
        duckdb_threads=_positive_int(runtime, "duckdb_threads", 4),
        duckdb_max_temp_directory_size=_memory_size(
            runtime,
            "duckdb_max_temp_directory_size",
            "64GB",
        ),
    )


def verify_base_sha256(config: InstitutionConfig) -> str:
    """Detect a base-file change between configuration validation and build/query."""

    if not config.base_db.is_file():
        raise InstitutionConfigError(f"V2.1 base database no longer exists: {config.base_db}")
    actual_hash = sha256_file(config.base_db)
    if actual_hash != config.base_sha256:
        raise InstitutionConfigError("V2.1 base SHA-256 changed after sidecar config validation")
    if config.expected_base_sha256 is not None and actual_hash != config.expected_base_sha256:
        raise InstitutionConfigError("V2.1 base SHA-256 no longer matches configured expected hash")
    return actual_hash


from .fileutil import sha256_file  # 8a: implementation centralized in fileutil


def _table(value: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    table = value.get(name)
    if not isinstance(table, Mapping):
        raise InstitutionConfigError(f"[{name}] table is required")
    return table


def _optional_table(value: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    table = value.get(name, {})
    if not isinstance(table, Mapping):
        raise InstitutionConfigError(f"{name} must be a TOML table")
    return table


def _string(table: Mapping[str, Any], key: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise InstitutionConfigError(f"{key} must be a non-empty string")
    return value.strip()


def _list(table: Mapping[str, Any], key: str) -> list[Any]:
    value = table.get(key)
    if not isinstance(value, list):
        raise InstitutionConfigError(f"{key} must be an array")
    return value


def _date(table: Mapping[str, Any], key: str) -> date:
    return _date_value(table.get(key), key)


def _date_value(value: Any, field_name: str) -> date:
    if not isinstance(value, str):
        raise InstitutionConfigError(f"{field_name} must be an ISO date string")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise InstitutionConfigError(f"{field_name} must be an ISO date string") from exc


def _path(base_dir: Path, table: Mapping[str, Any], key: str) -> Path:
    value = _string(table, key)
    candidate = Path(value).expanduser()
    return (candidate if candidate.is_absolute() else base_dir / candidate).resolve()


def _optional_sha256(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) != 64:
        raise InstitutionConfigError(f"{field_name} must be a 64-character SHA-256 hex digest")
    normalized = value.lower()
    if any(character not in "0123456789abcdef" for character in normalized):
        raise InstitutionConfigError(f"{field_name} must be a 64-character SHA-256 hex digest")
    return normalized


def _memory_size(table: Mapping[str, Any], key: str, default: str) -> str:
    value = table.get(key, default)
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*(?:MB|GB|TB)", value, re.IGNORECASE):
        raise InstitutionConfigError(f"institution.runtime.{key} must look like '16GB' or '512MB'")
    return value.upper()


def _positive_int(table: Mapping[str, Any], key: str, default: int) -> int:
    value = table.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise InstitutionConfigError(f"institution.runtime.{key} must be a positive integer")
    return value


def _must_be_within(path: Path, parent: Path, field_name: str) -> None:
    try:
        path.relative_to(parent)
    except ValueError as exc:
        raise InstitutionConfigError(f"institution.paths.{field_name} must be inside {parent}") from exc
