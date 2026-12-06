"""Typed configuration for fund holdings release builds."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any


Q2_PROVISIONAL_MAX_PERIOD = date(2026, 6, 30)
QUARTERLY_MAX_PERIOD = date(2026, 9, 30)
RELEASE_STATUSES = frozenset(
    {
        "NOT_AVAILABLE",
        "FETCHED_PARTIAL",
        "QUARTERLY_COMPLETE",
        "INTERIM_COMPLETE",
        "SUPERSEDED",
    }
)
DEFAULT_FULL_DISCLOSURE_PERIOD_ENDS = (
    date(2022, 12, 31),
    date(2023, 6, 30),
    date(2023, 12, 31),
    date(2024, 6, 30),
    date(2024, 12, 31),
    date(2025, 6, 30),
    date(2025, 12, 31),
)


class ConfigError(ValueError):
    """Raised when a baseline configuration violates the release contract."""


@dataclass(frozen=True, slots=True)
class Config:
    """Resolved, validated package configuration.

    Every filesystem location consumed by the package is resolved from TOML.
    The legacy warehouse and market cache are read-only source locations.
    """

    config_path: Path
    project_name: str
    schema_version: str
    comparison_baseline: date
    published_period_start: date
    max_period_end: date
    max_period_label: str
    published_period_ends: tuple[date, ...]
    release_status: str
    full_disclosure_period_ends: tuple[date, ...]
    legacy_snapshot_table: str
    legacy_read_only: bool
    supplemental_snapshot: Path | None
    supplemental_coverage: Path | None
    company_tracking_dir: Path | None
    legacy_db: Path
    market_cache: Path
    output_dir: Path
    output_db: Path
    report_dir: Path
    export_dir: Path
    web_dist_path: Path
    web_dist_fallback_path: Path
    runtime_dir: Path
    run_lock: Path
    jobs_dir: Path
    heartbeat_seconds: int
    bind_host: str
    bind_port: int
    expected: Mapping[str, Any] = field(default_factory=dict)
    f10_excluded_calibration_run_ids: tuple[str, ...] = ()

    @property
    def standard_period_ends(self) -> tuple[date, ...]:
        """All allowed report periods, including the comparison baseline."""

        return (self.comparison_baseline, *self.published_period_ends)

    @property
    def dashboard_dist_path(self) -> Path:
        """Prefer the configured generated dashboard, then its package fallback."""

        if (self.web_dist_path / "index.html").is_file():
            return self.web_dist_path
        return self.web_dist_fallback_path


def default_config_path() -> Path:
    """Locate the repository baseline without assuming an interpreter location."""

    configured = os.environ.get("FUND_HOLDINGS_CONFIG")
    if configured:
        return Path(configured).expanduser().resolve()

    candidates = (
        Path.cwd() / "config" / "q1-baseline.toml",
        Path.cwd() / "config" / "q1-baseline.example.toml",
        Path(__file__).resolve().parents[2] / "config" / "q1-baseline.toml",
        Path(__file__).resolve().parents[3] / "config" / "q1-baseline.toml",
        Path(__file__).resolve().parents[3] / "config" / "q1-baseline.example.toml",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise ConfigError("No baseline config found; pass --config <path>.")


def load_config(path: str | Path | None = None) -> Config:
    """Load and validate a release TOML file."""

    config_path = (Path(path).expanduser() if path else default_config_path()).resolve()
    if not config_path.is_file():
        raise ConfigError(f"Config file does not exist: {config_path}")

    try:
        with config_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {config_path}: {exc}") from exc

    project = _table(raw, "project")
    release = _table(raw, "release")
    source = _table(raw, "source")
    paths = _table(raw, "paths")
    runtime = _table(raw, "runtime")
    server = _table(raw, "server")
    base_dir = config_path.parent

    config = Config(
        config_path=config_path,
        project_name=_string(project, "name"),
        schema_version=_string(project, "schema_version"),
        comparison_baseline=_date(release, "comparison_baseline"),
        published_period_start=_date(release, "published_period_start"),
        max_period_end=_date(release, "max_period_end"),
        max_period_label=_string(release, "max_period_label"),
        published_period_ends=tuple(_date_value(value, "release.published_period_ends") for value in _list(release, "published_period_ends")),
        release_status=_release_status(release.get("release_status", "INTERIM_COMPLETE")),
        full_disclosure_period_ends=tuple(
            _date_value(value, "release.full_disclosure_period_ends")
            for value in _list_or_default(
                release,
                "full_disclosure_period_ends",
                [value.isoformat() for value in DEFAULT_FULL_DISCLOSURE_PERIOD_ENDS],
            )
        ),
        legacy_snapshot_table=_string(source, "legacy_snapshot_table"),
        legacy_read_only=_bool(source, "legacy_read_only"),
        supplemental_snapshot=_optional_path(base_dir, source, "supplemental_snapshot"),
        supplemental_coverage=_optional_path(base_dir, source, "supplemental_coverage"),
        company_tracking_dir=_optional_path(base_dir, source, "company_tracking_dir"),
        legacy_db=_path(base_dir, paths, "legacy_db"),
        market_cache=_path(base_dir, paths, "market_cache"),
        output_dir=_path(base_dir, paths, "output_dir"),
        output_db=_path(base_dir, paths, "output_db"),
        report_dir=_path(base_dir, paths, "report_dir"),
        export_dir=_path(base_dir, paths, "export_dir"),
        web_dist_path=_path(base_dir, paths, "web_dist_path"),
        web_dist_fallback_path=_path(base_dir, paths, "web_dist_fallback_path"),
        runtime_dir=_path(base_dir, paths, "runtime_dir"),
        run_lock=_path(base_dir, paths, "run_lock"),
        jobs_dir=_path(base_dir, paths, "jobs_dir"),
        heartbeat_seconds=_positive_int(runtime, "heartbeat_seconds"),
        bind_host=_string(server, "host"),
        bind_port=_port(server, "port"),
        expected=dict(_optional_table(raw, "expected")),
        f10_excluded_calibration_run_ids=_string_list(_optional_table(raw, "f10"), "excluded_calibration_run_ids"),
    )
    _validate(config)
    return config


_EXPECTED_INT_KEYS = frozenset(
    {"duplicate_loser_count", "post_2026q1_exclusions", "q1_share_codes", "q1_products"}
)
_EXPECTED_INT_MAP_KEYS = frozenset({"duplicate_period_counts", "f10_source_counts"})
_EXPECTED_KEYS = _EXPECTED_INT_KEYS | _EXPECTED_INT_MAP_KEYS | frozenset(
    {"duplicate_announcement_fingerprint", "ac_share_name_pair"}
)


def _optional_table(value: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    table = value.get(name)
    if table is None:
        return {}
    if not isinstance(table, Mapping):
        raise ConfigError(f"[{name}] must be a table.")
    return table


def _string_list(table: Mapping[str, Any], key: str) -> tuple[str, ...]:
    if key not in table:
        return ()
    value = table[key]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{key} must be an array of strings.")
    return tuple(item.strip().lower() for item in value if item.strip())


def _validate_expected(expected: Mapping[str, Any]) -> None:
    unknown = set(expected) - _EXPECTED_KEYS
    if unknown:
        raise ConfigError(f"[expected] contains unknown keys: {', '.join(sorted(unknown))}.")
    for key in _EXPECTED_INT_KEYS & set(expected):
        value = expected[key]
        if not isinstance(value, int) or isinstance(value, bool):
            raise ConfigError(f"expected.{key} must be an integer.")
    for key in _EXPECTED_INT_MAP_KEYS & set(expected):
        value = expected[key]
        if not isinstance(value, Mapping) or not all(
            isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
            for k, v in value.items()
        ):
            raise ConfigError(f"expected.{key} must be a table of string -> integer.")
    fingerprint = expected.get("duplicate_announcement_fingerprint")
    if fingerprint is not None and (
        not isinstance(fingerprint, list)
        or len(fingerprint) != 4
        or not all(isinstance(item, int) and not isinstance(item, bool) for item in fingerprint)
    ):
        raise ConfigError("expected.duplicate_announcement_fingerprint must be an array of 4 integers.")
    name_pair = expected.get("ac_share_name_pair")
    if name_pair is not None and (
        not isinstance(name_pair, list)
        or len(name_pair) != 2
        or not all(isinstance(item, str) and item.strip() for item in name_pair)
    ):
        raise ConfigError("expected.ac_share_name_pair must be an array of 2 non-empty strings.")


def _validate(config: Config) -> None:
    if config.project_name != "fund_holdings":
        raise ConfigError("project.name must be 'fund_holdings'.")
    if config.schema_version != "2.1.0":
        raise ConfigError("project.schema_version must be '2.1.0'.")
    if config.max_period_end > QUARTERLY_MAX_PERIOD:
        raise ConfigError("max_period_end must not exceed the supported quarterly cap of 2026-09-30.")
    # The release boundary is TOML-authoritative (F-03); code validates shape only.
    if config.comparison_baseline >= config.published_period_start:
        raise ConfigError("comparison_baseline must precede published_period_start.")
    _validate_expected(config.expected)
    if not config.published_period_ends:
        raise ConfigError("release.published_period_ends must not be empty.")
    if tuple(sorted(set(config.published_period_ends))) != config.published_period_ends:
        raise ConfigError("release.published_period_ends must be unique and ordered.")
    if config.published_period_ends[0] != config.published_period_start:
        raise ConfigError("The first published period must equal published_period_start.")
    if config.published_period_ends[-1] != config.max_period_end:
        raise ConfigError("The final published period must equal max_period_end.")
    if any(period > config.max_period_end for period in config.published_period_ends):
        raise ConfigError("A published period exceeds max_period_end.")
    if not config.full_disclosure_period_ends:
        raise ConfigError("release.full_disclosure_period_ends must not be empty.")
    if tuple(sorted(set(config.full_disclosure_period_ends))) != config.full_disclosure_period_ends:
        raise ConfigError("release.full_disclosure_period_ends must be unique and ordered.")
    if any(period not in config.standard_period_ends for period in config.full_disclosure_period_ends):
        raise ConfigError("full_disclosure_period_ends must be a subset of standard periods.")
    if config.release_status != "INTERIM_COMPLETE" and config.max_period_end in config.full_disclosure_period_ends:
        raise ConfigError("A non-interim release must not enter the full-disclosure transition period.")
    if not config.legacy_read_only:
        raise ConfigError("The legacy warehouse must remain read-only.")
    if not config.legacy_snapshot_table:
        raise ConfigError("source.legacy_snapshot_table is required.")
    if not config.legacy_db.is_file():
        raise ConfigError(f"Legacy warehouse does not exist: {config.legacy_db}")
    if not config.market_cache.is_dir():
        raise ConfigError(f"Market cache does not exist: {config.market_cache}")
    if config.output_db == config.legacy_db:
        raise ConfigError("output_db must not overwrite the legacy warehouse.")
    _must_be_within(config.output_db, config.output_dir, "output_db")
    _must_be_within(config.report_dir, config.output_dir, "report_dir")
    _must_be_within(config.export_dir, config.output_dir, "export_dir")
    _must_be_within(config.web_dist_path, config.output_dir, "web_dist_path")
    _must_be_within(config.runtime_dir, config.output_dir, "runtime_dir")
    _must_be_within(config.run_lock, config.runtime_dir, "run_lock")
    _must_be_within(config.jobs_dir, config.runtime_dir, "jobs_dir")
    if config.bind_host != "127.0.0.1":
        raise ConfigError("server.host must bind only to 127.0.0.1.")


def _must_be_within(path: Path, parent: Path, field_name: str) -> None:
    try:
        path.relative_to(parent)
    except ValueError as exc:
        raise ConfigError(f"paths.{field_name} must be inside {parent}.") from exc


def _table(value: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    table = value.get(name)
    if not isinstance(table, Mapping):
        raise ConfigError(f"[{name}] table is required.")
    return table


def _string(table: Mapping[str, Any], key: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key} must be a non-empty string.")
    return value.strip()


def _bool(table: Mapping[str, Any], key: str) -> bool:
    value = table.get(key)
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be a boolean.")
    return value


def _list(table: Mapping[str, Any], key: str) -> list[Any]:
    value = table.get(key)
    if not isinstance(value, list):
        raise ConfigError(f"{key} must be an array.")
    return value


def _list_or_default(table: Mapping[str, Any], key: str, default: list[Any]) -> list[Any]:
    if key not in table:
        return default
    return _list(table, key)


def _release_status(value: Any) -> str:
    if not isinstance(value, str) or value not in RELEASE_STATUSES:
        allowed = ", ".join(sorted(RELEASE_STATUSES))
        raise ConfigError(f"release_status must be one of: {allowed}.")
    return value


def _date(table: Mapping[str, Any], key: str) -> date:
    return _date_value(table.get(key), key)


def _date_value(value: Any, field_name: str) -> date:
    if not isinstance(value, str):
        raise ConfigError(f"{field_name} must be an ISO date string.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ConfigError(f"{field_name} must be an ISO date string.") from exc


def _path(base_dir: Path, table: Mapping[str, Any], key: str) -> Path:
    value = _string(table, key)
    candidate = Path(value).expanduser()
    return (candidate if candidate.is_absolute() else base_dir / candidate).resolve()


def _optional_path(base_dir: Path, table: Mapping[str, Any], key: str) -> Path | None:
    if key not in table:
        return None
    return _path(base_dir, table, key)


def _positive_int(table: Mapping[str, Any], key: str) -> int:
    value = table.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ConfigError(f"{key} must be a positive integer.")
    return value


def _port(table: Mapping[str, Any], key: str) -> int:
    value = _positive_int(table, key)
    if value > 65535:
        raise ConfigError(f"{key} must be between 1 and 65535.")
    return value
