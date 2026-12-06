"""Step 8c contract tests: dual timestamp formats and unified run-id helpers."""

from __future__ import annotations

import re

import pytest

from fund_holdings import normalization
from fund_holdings.institution_audit import _utc_now as institution_audit_utc_now
from fund_holdings.timeutil import new_run_id, now_utc, now_utc_z, safe_run_id


def test_now_utc_keeps_plus_offset_format() -> None:
    value = now_utc()
    assert value.endswith("+00:00")
    assert "Z" not in value
    assert "." not in value.split("+")[0], "seconds precision, no microseconds"


def test_now_utc_z_keeps_z_suffix_manifest_format() -> None:
    value = now_utc_z()
    assert value.endswith("Z")
    assert "+00:00" not in value
    assert "." not in value[:-1], "seconds precision, no microseconds"


def test_institution_audit_manifest_timestamp_stays_z_suffixed() -> None:
    # Characterization lock: the institution audit manifest format must not drift.
    assert institution_audit_utc_now().endswith("Z")


def test_new_run_id_prefixes() -> None:
    assert new_run_id().startswith("fund_holdings_v2_1_")
    assert new_run_id("institution_v2_2_").startswith("institution_v2_2_")
    assert re.search(r"\d{8}T\d{6}Z$", new_run_id())


def test_safe_run_id_rules() -> None:
    assert safe_run_id("run id/with:chars") == "run_id_with_chars"
    assert safe_run_id("x" * 200) == "x" * 120
    with pytest.raises(ValueError, match="run_id"):
        safe_run_id("///")


def test_normalization_reexports_timeutil() -> None:
    assert normalization.now_utc is now_utc
    assert normalization.new_run_id is new_run_id
    assert normalization.safe_run_id is safe_run_id
