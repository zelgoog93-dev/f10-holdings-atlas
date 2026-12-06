"""Tests for the staged Institution V2.2 workflow helpers (F-05)."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from fund_holdings.institution_config import load_institution_config
from fund_holdings.institution_ingest import FORMAL_PERIODS
from fund_holdings.institution_workflow import prepare_institution_fetch_inputs

_TOML = """
[release]
published_period_ends = ["2023-03-31", "2026-03-31"]

[institution]
enabled = true
schema_version = "2.2.0"
formal_max_period_end = "2026-03-31"
comparison_baseline = "2022-12-31"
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


def _fixture(tmp_path: Path, stock_codes: list[str | None]) -> Path:
    base_path = tmp_path / "base.duckdb"
    with duckdb.connect(str(base_path)) as connection:
        connection.execute("CREATE SCHEMA core")
        connection.execute("CREATE TABLE core.fact_product_stock_disclosure (stock_code VARCHAR)")
        for code in stock_codes:
            connection.execute("INSERT INTO core.fact_product_stock_disclosure VALUES (?)", [code])
    config_path = tmp_path / "institution.toml"
    config_path.write_text(_TOML, encoding="utf-8")
    return load_institution_config(config_path)


def test_prepare_publishes_sorted_validated_universe_and_periods(tmp_path: Path) -> None:
    config = _fixture(
        tmp_path,
        [
            " 600001.sh ",  # case/whitespace noise must be normalized
            "688981.SH",
            "300750.SZ",
            "830799.BJ",
            "12345.SH",  # five digits: outside the A-share code shape, filtered
            "not-a-code",
            None,
        ],
    )

    result = prepare_institution_fetch_inputs(config)

    assert result["status"] == "PASSED"
    assert result["stock_count"] == 4
    assert result["period_count"] == len(FORMAL_PERIODS)
    stocks = Path(result["stock_list_path"]).read_text(encoding="ascii").splitlines()
    assert stocks == ["300750.SZ", "600001.SH", "688981.SH", "830799.BJ"]
    periods = Path(result["period_list_path"]).read_text(encoding="ascii").splitlines()
    assert periods == list(FORMAL_PERIODS)
    assert result["includes_star_market"] is True
    assert result["includes_chinext"] is True
    assert result["includes_beijing"] is True


def test_prepare_flags_absent_segments(tmp_path: Path) -> None:
    config = _fixture(tmp_path, ["600001.SH"])
    result = prepare_institution_fetch_inputs(config)
    assert result["includes_star_market"] is False
    assert result["includes_chinext"] is False
    assert result["includes_beijing"] is False


def test_prepare_fails_closed_on_empty_universe(tmp_path: Path) -> None:
    config = _fixture(tmp_path, ["not-a-code", None])
    with pytest.raises(RuntimeError, match="no valid A-share stock universe"):
        prepare_institution_fetch_inputs(config)
    assert not (config.reference_dir / "institution_stock_universe.txt").exists()
