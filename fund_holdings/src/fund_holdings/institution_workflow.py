"""Operational helpers for the staged Institution V2.2 workflow."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any

import duckdb

from .institution_config import InstitutionConfig, load_institution_config
from .institution_ingest import FORMAL_PERIODS, normalize_institution_holder_raw


def prepare_institution_fetch_inputs(
    config: InstitutionConfig | str | Path,
) -> dict[str, Any]:
    """Publish deterministic stock and period lists without opening the base for writes."""

    resolved = _as_config(config)
    with duckdb.connect(str(resolved.base_db), read_only=True) as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT upper(trim(stock_code)) AS stock_code
            FROM core.fact_product_stock_disclosure
            WHERE regexp_matches(upper(trim(stock_code)), '^[0-9]{6}\\.(SH|SZ|BJ)$')
            ORDER BY stock_code
            """
        ).fetchall()
    stocks = [str(row[0]) for row in rows]
    if not stocks:
        raise RuntimeError("V2.1 base returned no valid A-share stock universe")
    if any(not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", value) for value in stocks):
        raise RuntimeError("Prepared institution stock universe contains an invalid code")

    resolved.reference_dir.mkdir(parents=True, exist_ok=True)
    stock_path = resolved.reference_dir / "institution_stock_universe.txt"
    period_path = resolved.reference_dir / "institution_formal_periods.txt"
    _atomic_lines(stock_path, stocks)
    _atomic_lines(period_path, list(FORMAL_PERIODS))
    return {
        "status": "PASSED",
        "stock_count": len(stocks),
        "period_count": len(FORMAL_PERIODS),
        "stock_list_path": str(stock_path),
        "period_list_path": str(period_path),
        "includes_star_market": any(value.startswith(("688", "689")) for value in stocks),
        "includes_chinext": any(value.startswith(("300", "301")) for value in stocks),
        "includes_beijing": any(value.endswith(".BJ") for value in stocks),
    }


def normalize_institution_inputs(
    config: InstitutionConfig | str | Path,
) -> dict[str, Any]:
    """Normalize completed raw ledgers as a separate, restartable stage."""

    resolved = _as_config(config)
    alias_path = resolved.reference_dir / "institution_alias_seed.csv"
    return normalize_institution_holder_raw(
        resolved.raw_dir,
        resolved.normalized_dir,
        alias_registry=alias_path if alias_path.is_file() else None,
    )


_as_config = InstitutionConfig.from_any  # 8b: centralized in institution_config


from .fileutil import write_text_atomic as _fu_write_text_atomic  # 8g: centralized in fileutil


def _atomic_lines(path: Path, values: list[str]) -> None:
    _fu_write_text_atomic(path, "\n".join(values) + "\n", fsync=True, encoding="ascii", newline="\n")
