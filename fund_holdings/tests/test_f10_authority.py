"""F-03 contract tests: config-driven F10 authority and externalized expected counts.

Locks the new explicit semantics: the interrupted-supplement exclusion is declared
via release config ([f10].excluded_calibration_run_ids), never by substring matching;
release expectation counts live in the TOML [expected] table with code constants as
fallback defaults only.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from fund_holdings import builder
from fund_holdings.audit import _expected_value
from fund_holdings.config import ConfigError, load_config
from fund_holdings.f10 import (
    CALIBRATION_SOURCE_TO_VERIFICATION_STATUS,
    load_f10_excluded_calibration_run_ids,
)
from fund_holdings.institution_config import load_institution_config

_LEGACY_DDL = """
CREATE TABLE research.stock_report_period_trend_calibrated (
    stock_code VARCHAR, stock_name VARCHAR, industry_l2_name VARCHAR,
    report_period_end DATE, calibration_source VARCHAR,
    f10_fetch_status VARCHAR, f10_reconcile_status VARCHAR,
    f10_abs_summary_market_value_pct_circ_mv_diff DOUBLE,
    correction_recommended BOOLEAN,
    attribution_main_reason VARCHAR, attribution_secondary_reason VARCHAR,
    calibration_run_id VARCHAR, calibration_created_at_utc TIMESTAMP
)
"""

_LEGACY_ROWS = """
INSERT INTO research.stock_report_period_trend_calibrated VALUES
  ('600001.SH','One','Software',DATE '2026-03-31','f10_deep_reconciled','OK','OK',0.1,FALSE,'r','s','run-a','2026-06-01 00:00:00'),
  ('600002.SH','Two','Software',DATE '2026-03-31','local_kept_f10_available','OK','OK',0.2,FALSE,'r','s','run-b','2026-06-01 00:00:00'),
  ('600003.SH','Three','Software',DATE '2026-03-31','local_kept_f10_summary_only','OK','OK',NULL,FALSE,'r','s','run-c','2026-06-01 00:00:00'),
  ('600004.SH','Four','Software',DATE '2026-03-31','local_only','MISSING','MISSING',NULL,FALSE,'r','s','run-454-supplement','2026-06-01 00:00:00'),
  ('600005.SH','Five','Software',DATE '2026-03-31','mystery_source','OK','OK',NULL,FALSE,'r','s','run-d','2026-06-01 00:00:00'),
  ('600001.SH','One','Software',DATE '2026-03-31','local_only','MISSING','MISSING',NULL,FALSE,'r','s','run-old','2026-05-01 00:00:00'),
  ('600006.SH','Six','Software',DATE '2020-03-31','local_only','MISSING','MISSING',NULL,FALSE,'r','s','run-e','2026-06-01 00:00:00')
"""


def _legacy_db(tmp_path: Path) -> Path:
    path = tmp_path / "legacy.duckdb"
    with duckdb.connect(str(path)) as conn:
        conn.execute("CREATE SCHEMA research")
        conn.execute(_LEGACY_DDL)
        conn.execute(_LEGACY_ROWS)
    return path


def _quality_rows(tmp_path: Path, excluded: tuple[str, ...] = ()) -> list[tuple]:
    legacy = _legacy_db(tmp_path)
    conn = duckdb.connect(":memory:")
    try:
        conn.execute("CREATE SCHEMA staging")
        conn.execute(f"ATTACH '{legacy.as_posix()}' AS legacy (READ_ONLY)")
        builder._create_quality_metadata(conn, excluded_calibration_run_ids=excluded)
        return conn.execute(
            "SELECT stock_code, calibration_source, f10_verification_status "
            "FROM staging.f10_quality_metadata ORDER BY stock_code"
        ).fetchall()
    finally:
        conn.close()


def test_verification_status_mapping_and_unknown_fallback(tmp_path: Path) -> None:
    rows = _quality_rows(tmp_path)
    by_stock = {stock: (source, status) for stock, source, status in rows}
    assert by_stock["600001.SH"] == ("f10_deep_reconciled", "f10_deep_reconciled")
    assert by_stock["600002.SH"] == ("local_kept_f10_available", "f10_available")
    assert by_stock["600003.SH"] == ("local_kept_f10_summary_only", "f10_summary_only")
    assert by_stock["600005.SH"] == ("mystery_source", "f10_unclassified")
    # The mapping constant is the single source of truth for the SQL CASE arms.
    assert CALIBRATION_SOURCE_TO_VERIFICATION_STATUS["local_kept_f10_available"] == "f10_available"


def test_latest_calibration_wins_dedup_and_period_filter(tmp_path: Path) -> None:
    rows = _quality_rows(tmp_path)
    stocks = [stock for stock, _, _ in rows]
    assert stocks.count("600001.SH") == 1  # older run-old loses quality_rank
    assert "600006.SH" not in stocks  # outside standard periods


def test_default_empty_exclusion_keeps_454_substring_run_ids(tmp_path: Path) -> None:
    """New explicit semantics: a '454' substring alone must never exclude a run."""
    rows = _quality_rows(tmp_path)
    assert "600004.SH" in {stock for stock, _, _ in rows}


def test_configured_exclusion_removes_exact_run_ids_case_insensitively(tmp_path: Path) -> None:
    rows = _quality_rows(tmp_path, excluded=load_f10_excluded_calibration_run_ids(
        {"f10": {"excluded_calibration_run_ids": ["RUN-454-Supplement"]}}
    ))
    assert "600004.SH" not in {stock for stock, _, _ in rows}


def test_loader_defaults_and_validation() -> None:
    assert load_f10_excluded_calibration_run_ids(None) == ()
    assert load_f10_excluded_calibration_run_ids({}) == ()
    assert load_f10_excluded_calibration_run_ids(
        {"f10_excluded_calibration_run_ids": [" Run-X ", ""]}
    ) == ("run-x",)
    with pytest.raises(ValueError, match="excluded_calibration_run_ids"):
        load_f10_excluded_calibration_run_ids({"f10": {"excluded_calibration_run_ids": "run-x"}})


_BASELINE_TOML = """
[project]
name = "fund_holdings"
schema_version = "2.1.0"

[release]
comparison_baseline = "{baseline}"
published_period_start = "2023-03-31"
max_period_end = "2026-03-31"
max_period_label = "2026Q1"
published_period_ends = ["2023-03-31", "2026-03-31"]
full_disclosure_period_ends = ["2023-03-31"]

[source]
legacy_snapshot_table = "research.fund_holding_snapshot_ready"
legacy_read_only = true

[paths]
legacy_db = "legacy.duckdb"
market_cache = "market_cache"
output_dir = "out"
output_db = "out/holdings.duckdb"
report_dir = "out/reports"
export_dir = "out/exports"
web_dist_path = "out/web-dist"
web_dist_fallback_path = "out/web-fallback"
runtime_dir = "out/runtime"
run_lock = "out/runtime/fund_holdings.lock"
jobs_dir = "out/runtime/jobs"

[runtime]
heartbeat_seconds = 15

[server]
host = "127.0.0.1"
port = 8765
"""

_EXTRA_TABLES = """
[f10]
excluded_calibration_run_ids = ["run-454-supplement"]

[expected]
duplicate_loser_count = 442
duplicate_announcement_fingerprint = [442, 19, 77, 71]
duplicate_period_counts = { "2022-12-31" = 35, "2025-12-31" = 220 }
post_2026q1_exclusions = 333
q1_share_codes = 8086
q1_products = 5445
f10_source_counts = { f10_deep_reconciled = 125, local_kept_f10_available = 762 }
ac_share_name_pair = ["万家上证科创板100指数增强A", "万家上证科创板100指数增强C"]
"""


def _write_baseline(tmp_path: Path, *, baseline: str = "2022-12-31", extra: str = "") -> Path:
    (tmp_path / "legacy.duckdb").touch()
    (tmp_path / "market_cache").mkdir(exist_ok=True)
    config_path = tmp_path / "baseline.toml"
    config_path.write_text(_BASELINE_TOML.format(baseline=baseline) + extra, encoding="utf-8")
    return config_path


def test_load_config_exposes_expected_and_f10_tables(tmp_path: Path) -> None:
    config = load_config(_write_baseline(tmp_path, extra=_EXTRA_TABLES))
    assert config.f10_excluded_calibration_run_ids == ("run-454-supplement",)
    assert config.expected["q1_share_codes"] == 8086
    assert config.expected["duplicate_period_counts"]["2025-12-31"] == 220
    assert load_f10_excluded_calibration_run_ids(config) == ("run-454-supplement",)


def test_load_config_defaults_without_optional_tables(tmp_path: Path) -> None:
    config = load_config(_write_baseline(tmp_path))
    assert config.f10_excluded_calibration_run_ids == ()
    assert dict(config.expected) == {}


def test_comparison_baseline_is_toml_authoritative_with_shape_validation(tmp_path: Path) -> None:
    # Reversed contract: TOML owns the boundary; code validates shape only.
    config = load_config(_write_baseline(tmp_path, baseline="2021-12-31"))
    assert str(config.comparison_baseline) == "2021-12-31"
    with pytest.raises(ConfigError, match="comparison_baseline"):
        load_config(_write_baseline(tmp_path, baseline="2024-01-01"))


def test_expected_value_resolution_order() -> None:
    nested = {"expected": {"q1_share_codes": 8000}}
    flat = {"expected_q1_share_codes": 8001}
    assert _expected_value(nested, "q1_share_codes", default=8086) == 8000
    assert _expected_value(flat, "q1_share_codes", default=8086) == 8001
    assert _expected_value({}, "q1_share_codes", default=8086) == 8086
    assert _expected_value(None, "q1_share_codes", default=8086) == 8086


_INSTITUTION_TOML = """
[release]
published_period_ends = ["2023-03-31", "2026-03-31"]

[institution]
enabled = true
schema_version = "2.2.0"
formal_max_period_end = "{formal_max}"
comparison_baseline = "{baseline}"
count_unit_default = "manager"

[institution.paths]
base_db = "base.duckdb"
output_db = "sidecar.duckdb"
candidate_dir = "candidates"
raw_dir = "raw"
normalized_dir = "normalized"
reference_dir = "reference"
report_dir = "reports"
export_dir = "exports"
runtime_dir = "runtime"
"""


def _write_institution(tmp_path: Path, *, baseline: str, formal_max: str) -> Path:
    (tmp_path / "base.duckdb").touch()
    config_path = tmp_path / "institution.toml"
    config_path.write_text(
        _INSTITUTION_TOML.format(baseline=baseline, formal_max=formal_max), encoding="utf-8"
    )
    return config_path


def test_institution_boundary_is_toml_authoritative_with_shape_validation(tmp_path: Path) -> None:
    config = load_institution_config(
        _write_institution(tmp_path, baseline="2021-12-31", formal_max="2026-03-31")
    )
    assert str(config.comparison_baseline) == "2021-12-31"
    with pytest.raises(Exception, match="comparison_baseline"):
        load_institution_config(
            _write_institution(tmp_path, baseline="2024-01-01", formal_max="2026-03-31")
        )
