"""Shared UTC timestamps and run-id helpers (step 8c).

Two timestamp formats exist on purpose: ``now_utc()`` keeps the ``+00:00``
suffix used by every V2.1 artifact, while ``now_utc_z()`` keeps the ``Z``
suffix written into the institution audit manifest.  Do not unify them —
manifest bytes are fingerprinted.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def now_utc_z() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_run_id(prefix: str = "fund_holdings_v2_1_") -> str:
    return prefix + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def safe_run_id(value: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_.-]+", "_", value).strip("._")
    if not cleaned:
        raise ValueError("run_id must contain at least one ASCII letter or digit")
    return cleaned[:120]
