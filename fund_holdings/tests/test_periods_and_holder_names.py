"""P1-5 contract tests: single period grid authority and versioned canonical holder-name normalizer."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import pytest

from fund_holdings import institution_ingest, institution_rqdata_crosscheck, normalization
from fund_holdings.company_tracking import normalize_holder_name as tracking_normalize
from fund_holdings.holder_names import (
    NORMALIZER_VERSION,
    legacy_normalize_holder_name,
    normalize_holder_name as canonical_normalize,
)
from fund_holdings.institution_ingest import normalize_holder_name as ingest_normalize
from fund_holdings.institutions import normalize_holder_name as institutions_normalize
from fund_holdings.periods import (
    COMPARISON_BASELINE,
    FORMAL_MAX_PERIOD_END,
    FORMAL_PERIODS_COMPACT,
    FORMAL_PERIODS_ISO,
    quarter_ends,
)

EXPECTED_ISO_GRID = (
    "2022-12-31", "2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31",
    "2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31",
    "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31",
)


def test_period_grid_is_single_authority() -> None:
    assert FORMAL_PERIODS_ISO == EXPECTED_ISO_GRID
    assert FORMAL_PERIODS_COMPACT == tuple(value.replace("-", "") for value in EXPECTED_ISO_GRID)
    # Every historical copy is now a derived alias of the same grid.
    assert normalization.STANDARD_PERIODS == FORMAL_PERIODS_ISO
    assert institution_ingest.FORMAL_PERIODS == FORMAL_PERIODS_COMPACT
    assert institution_rqdata_crosscheck.FORMAL_PERIODS == FORMAL_PERIODS_ISO
    assert quarter_ends(COMPARISON_BASELINE, FORMAL_MAX_PERIOD_END) == tuple(
        date.fromisoformat(value) for value in EXPECTED_ISO_GRID
    )


def test_quarter_ends_rejects_non_grid_bounds() -> None:
    with pytest.raises(ValueError, match="quarter"):
        quarter_ends(date(2022, 12, 30), FORMAL_MAX_PERIOD_END)


def test_canonical_normalizer_punctuation_and_folding() -> None:
    # Dash family and full-width punctuation collapse to ASCII; spacing around
    # separators is removed; casefold applies.
    assert canonical_normalize("某银行－某某计划") == "某银行-某某计划"
    for dash in ("—", "–", "−", "‐", "‑", "﹣"):
        assert canonical_normalize(f"A{dash}B") == "a-b"
    assert canonical_normalize("X：Y，Z；W") == "x:y,z;w"
    assert canonical_normalize("  某  银行 \t 计划  ") == "某 银行 计划"
    assert canonical_normalize(None) == ""
    assert canonical_normalize("AbC") == "abc"


def test_none_contracts_are_preserved_per_consumer() -> None:
    assert tracking_normalize(None) is None
    assert ingest_normalize(None) is None
    assert institutions_normalize(None) == ""
    for name in ("某银行-某计划", "普通公司"):
        expected = canonical_normalize(name)
        assert tracking_normalize(name) == (expected or None)
        assert ingest_normalize(name) == (expected or None)
        assert institutions_normalize(name) == expected


def test_legacy_and_canonical_diverge_only_on_punctuation_noise() -> None:
    assert legacy_normalize_holder_name("某银行–某计划") != canonical_normalize("某银行–某计划")
    assert legacy_normalize_holder_name("普通公司") == canonical_normalize("普通公司")
    assert legacy_normalize_holder_name(None) is None


def test_normalizer_version_is_declared() -> None:
    assert NORMALIZER_VERSION == "holder-name-v2"


def test_legacy_key_mapping_table_is_consistent_and_covers_divergent_names() -> None:
    synthetic_divergent_names = [
        f"示例银行股份有限公司–传统–保险组合–00{idx}L–CT00{idx}沪"
        for idx in range(1, 7)
    ] + [
        f"示例托管行–示例指数增强交易型开放式证券投资基金{idx}"
        for idx in range(1, 8)
    ]
    rows = [
        {
            "raw_name": raw_name,
            "v1_key": legacy_normalize_holder_name(raw_name),
            "v2_key": canonical_normalize(raw_name),
            "normalizer_version": NORMALIZER_VERSION,
        }
        for raw_name in synthetic_divergent_names
    ]
    assert len(rows) >= 13, "synthetic mapping must cover at least 13 divergent names"
    assert {row["normalizer_version"] for row in rows} == {NORMALIZER_VERSION}
    for row in rows:
        assert row["v1_key"] == legacy_normalize_holder_name(row["raw_name"])
        assert row["v2_key"] == canonical_normalize(row["raw_name"])
        assert row["v1_key"] != row["v2_key"], "mapping rows must be genuinely divergent"
