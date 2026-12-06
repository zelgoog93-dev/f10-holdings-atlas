"""Shared configuration and SQL normalization helpers for Fund Holdings v2."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .periods import FORMAL_PERIODS_ISO


SCHEMA_VERSION = "2.1.0"
BASELINE_PERIOD = "2022-12-31"
PUBLISHED_START_PERIOD = "2023-03-31"
PUBLISHED_END_PERIOD = "2026-03-31"
# Derived alias of the single period-grid authority (periods.py, P1-5).
STANDARD_PERIODS = FORMAL_PERIODS_ISO
FULL_DISCLOSURE_PERIODS = (
    "2022-12-31",
    "2023-06-30",
    "2023-12-31",
    "2024-06-30",
    "2024-12-31",
    "2025-06-30",
    "2025-12-31",
)
EXPECTED_DUPLICATE_LOSERS = 442
EXPECTED_DUPLICATE_PERIOD_COUNTS = {
    "2022-12-31": 35,
    "2023-06-30": 40,
    "2023-12-31": 120,
    "2024-06-30": 17,
    "2025-09-30": 10,
    "2025-12-31": 220,
}

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = PACKAGE_ROOT.parent
DEFAULT_LEGACY_DB_PATH = WORKSPACE_ROOT / "data" / "warehouse" / "holdings.duckdb"
DEFAULT_OUTPUT_DB_PATH = PACKAGE_ROOT / "holdings_q1_v2.duckdb"


def config_value(config: Any, *names: str, default: Any = None) -> Any:
    """Read a value from mapping- or attribute-style configuration objects."""

    if config is None:
        return default
    containers = [config]
    if isinstance(config, Mapping):
        nested = config.get("paths")
        if nested is not None:
            containers.append(nested)
    else:
        nested = getattr(config, "paths", None)
        if nested is not None:
            containers.append(nested)

    for container in containers:
        for name in names:
            if isinstance(container, Mapping):
                if name in container and container[name] is not None:
                    return container[name]
            elif hasattr(container, name):
                value = getattr(container, name)
                if value is not None:
                    return value
    return default


def config_path(config: Any, *names: str, default: Path | None = None) -> Path | None:
    value = config_value(config, *names, default=default)
    return Path(value).expanduser().resolve() if value is not None else None


def legacy_db_path(config: Any) -> Path:
    path = config_path(
        config,
        "legacy_db",
        "legacy_db_path",
        "legacy_path",
        "source_db_path",
        "source_path",
        default=DEFAULT_LEGACY_DB_PATH,
    )
    assert path is not None
    return path


def output_db_path(config: Any) -> Path:
    path = config_path(
        config,
        "output_db",
        "output_db_path",
        "target_db_path",
        "v2_db_path",
        "warehouse_path",
        "db_path",
        default=DEFAULT_OUTPUT_DB_PATH,
    )
    assert path is not None
    return path


def supplemental_snapshot_path(config: Any) -> Path | None:
    return config_path(config, "supplemental_snapshot", default=None)


def supplemental_coverage_path(config: Any) -> Path | None:
    return config_path(config, "supplemental_coverage", default=None)


def company_tracking_dir_path(config: Any) -> Path | None:
    return config_path(config, "company_tracking_dir", default=None)


def standard_periods_for(config: Any) -> tuple[str, ...]:
    """Resolve the release's standard report periods from configuration."""

    configured = config_value(config, "standard_period_ends", default=None)
    if configured is None:
        baseline = config_value(config, "comparison_baseline", default=BASELINE_PERIOD)
        published = config_value(config, "published_period_ends", default=STANDARD_PERIODS[1:])
        configured = (baseline, *published)
    return _validated_periods(configured, "standard_period_ends")


def full_disclosure_periods_for(config: Any, *, standard_periods: tuple[str, ...] | None = None) -> tuple[str, ...]:
    """Resolve full-holdings transition periods and fail closed for provisional caps."""

    periods = _validated_periods(
        config_value(config, "full_disclosure_period_ends", default=FULL_DISCLOSURE_PERIODS),
        "full_disclosure_period_ends",
    )
    standard = standard_periods or standard_periods_for(config)
    if any(period not in standard for period in periods):
        raise ValueError("full_disclosure_period_ends must be a subset of standard_period_ends")
    max_period = config_value(config, "max_period_end", default=standard[-1])
    max_period_text = _period_text(max_period, "max_period_end")
    release_status = release_status_for(config)
    if release_status != "INTERIM_COMPLETE" and max_period_text in periods:
        raise ValueError("A non-interim release must not enter the full-disclosure transition period")
    return periods


def release_status_for(config: Any) -> str:
    status = config_value(config, "release_status", default="INTERIM_COMPLETE")
    if status not in {
        "NOT_AVAILABLE",
        "FETCHED_PARTIAL",
        "QUARTERLY_COMPLETE",
        "INTERIM_COMPLETE",
        "SUPERSEDED",
    }:
        raise ValueError(f"Invalid release_status: {status!r}")
    return status


def _validated_periods(values: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list)) or not values:
        raise ValueError(f"{field_name} must be a non-empty ordered sequence")
    periods = tuple(_period_text(value, field_name) for value in values)
    if tuple(sorted(set(periods))) != periods:
        raise ValueError(f"{field_name} must contain unique ordered ISO dates")
    return periods


def _period_text(value: Any, field_name: str) -> str:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise ValueError(f"{field_name} must contain ISO dates") from exc
    raise ValueError(f"{field_name} must contain ISO dates")


def market_cache_path(config: Any) -> Path:
    path = config_path(
        config,
        "market_cache",
        "market_cache_db",
        "market_cache_path",
        default=legacy_db_path(config),
    )
    assert path is not None
    return path


from .dbutil import sql_literal  # 8d: centralized in dbutil (public re-export preserved)


def sql_dates(values: tuple[str, ...] = STANDARD_PERIODS) -> str:
    return ", ".join(f"DATE {sql_literal(value)}" for value in values)


from .timeutil import new_run_id as _tu_new_run_id, now_utc, safe_run_id  # 8c: centralized in timeutil


new_run_id = _tu_new_run_id


def share_class_sql(fund_name_sql: str = "fund_name") -> str:
    """Return a conservative A/B/C/D/E share-class classification expression.

    A bare trailing letter is stripped only when the preceding name ends in a
    known fund-product marker. This preserves product names such as ETF, LOF,
    and QDII instead of treating arbitrary final letters as share classes.
    """

    name = f"TRIM(COALESCE({fund_name_sql}, ''))"
    cases = []
    for share_class in "ABCDE":
        escaped = share_class.lower()
        cases.append(
            f"WHEN regexp_matches({name}, '(?i)(?:[()]\\s*{escaped}\\s*[()]|{escaped}(?:\\s*(?:class|share|类|份额))$|[^A-Z]{escaped}$)') THEN '{share_class}'"
        )
    return "CASE " + " ".join(cases) + " ELSE NULL END"


def product_identity_sql(company: str, name: str, share: str, period: str) -> str:
    """Isolate unidentified dynamic-release shares without inventing a fund identity."""
    return f"""md5(CASE
        WHEN {period} > DATE '{PUBLISHED_END_PERIOD}'
         AND (nullif(trim({company}), '') IS NULL OR nullif(trim({name}), '') IS NULL)
            THEN concat('__unresolved_share_identity__|', {share})
        ELSE concat(coalesce({company}, '__unknown_company__'), '|', {name})
    END)"""


def normalized_product_name_sql(fund_name_sql: str = "fund_name") -> str:
    """Return a conservative normalized product-name expression for DuckDB."""

    name = f"regexp_replace(TRIM(COALESCE({fund_name_sql}, '')), '\\s+', ' ')"
    explicit_suffix = r"(?i)(?:[()]\s*[A-E]\s*[()]|[A-E](?:\s*(?:class|share|类|份额)))$"
    bare_suffix = r"(?i)[^A-Z][A-E]$"
    return (
        "CASE "
        f"WHEN regexp_matches({name}, '{explicit_suffix}') THEN regexp_replace({name}, '{explicit_suffix}', '') "
        f"WHEN regexp_matches({name}, '{bare_suffix}') THEN left({name}, length({name}) - 1) "
        f"ELSE {name} END"
    )


def share_class(fund_name: str | None) -> str | None:
    """Classify only explicit A/B/C/D/E share-class suffixes in Python tests."""

    name = re.sub(r"\s+", " ", (fund_name or "").strip())
    for candidate in "ABCDE":
        if re.search(
            rf"(?:[()]\s*{candidate}\s*[()]|{candidate}(?:\s*(?:class|share|类|份额))$|[^A-Z]{candidate})$",
            name,
            flags=re.IGNORECASE,
        ):
            return candidate
    return None


def normalized_product_name(fund_name: str | None) -> str:
    """Normalize product names with the same conservative suffix rule as SQL."""

    name = re.sub(r"\s+", " ", (fund_name or "").strip())
    explicit = r"(?:[()]\s*[A-E]\s*[()]|[A-E](?:\s*(?:class|share|类|份额)))$"
    if re.search(explicit, name, flags=re.IGNORECASE):
        return re.sub(explicit, "", name, flags=re.IGNORECASE).strip()
    if re.search(r"[^A-Z][A-E]$", name, flags=re.IGNORECASE):
        return name[:-1].strip()
    return name


NORMALIZATION_CONTRACT_CASES = (
    ("万家上证科创板100指数增强A", "万家上证科创板100指数增强", "A"),
    ("万家上证科创板100指数增强C", "万家上证科创板100指数增强", "C"),
    ("华夏卓越成长A", "华夏卓越成长", "A"),
    ("华夏卓越成长E", "华夏卓越成长", "E"),
    ("兴证资管金麒麟兴享优选B", "兴证资管金麒麟兴享优选", "B"),
    ("华夏上证50ETF", "华夏上证50ETF", None),
    ("南方成长LOF", "南方成长LOF", None),
    ("全球精选QDII", "全球精选QDII", None),
    ("ABC", "ABC", None),
)


def assert_normalization_contract_examples() -> None:
    """Raise when a release-critical share-class normalization case regresses."""

    failures = [
        (name, expected_name, expected_class, normalized_product_name(name), share_class(name))
        for name, expected_name, expected_class in NORMALIZATION_CONTRACT_CASES
        if normalized_product_name(name) != expected_name or share_class(name) != expected_class
    ]
    if failures:
        raise AssertionError(f"normalization contract failures: {failures!r}")


def share_class_priority_sql(share_class_sql_expression: str) -> str:
    return (
        f"CASE {share_class_sql_expression} "
        "WHEN 'A' THEN 0 WHEN 'B' THEN 1 WHEN 'C' THEN 2 "
        "WHEN 'D' THEN 3 WHEN 'E' THEN 4 ELSE 9 END"
    )


def numeric_config(config: Any, name: str, default: float) -> float:
    value = float(config_value(config, name, default=default))
    if not value >= 0:
        raise ValueError(f"{name} must be non-negative")
    return value
