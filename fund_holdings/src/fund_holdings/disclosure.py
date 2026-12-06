"""One disclosure contract shared by acquisition, publication and the API."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

CONFIRMED = frozenset({"DISCLOSED_WITH_A_SHARE_ROWS", "DISCLOSED_NO_A_SHARE_ROWS",
                       "CONFIRMED", "DISCLOSED", "INTERIM_COMPLETE", "QUARTERLY_COMPLETE"})
FAILED = frozenset({"CALL_FAILED", "FAILED", "FETCH_FAILED", "ERROR"})


def disclosure_summary(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Count share-level evidence; an empty response never proves zero holdings."""
    shares: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = str(row.get("fund_share_code") or row.get("fund_id") or "").strip()
        if not key:
            raise ValueError("coverage row has no share key")
        evidence = {
            "status": str(row.get("coverage_status") or "").upper(),
            "state": str(row.get("request_state") or "").upper(),
            "error": row.get("error_category"),
        }
        if key in shares and shares[key] != evidence:
            raise ValueError(f"conflicting coverage for {key}")
        shares[key] = evidence
    confirmed = failed = unrequested = empty = other = unknown_request = 0
    for evidence in shares.values():
        status, state = evidence["status"], evidence["state"]
        if status in CONFIRMED and not evidence["error"] and "INCOMPLETE" not in state:
            confirmed += 1
        elif status in FAILED or evidence["error"] or "FAIL" in state or "INCOMPLETE" in state:
            failed += 1
        elif state.startswith("NOT_REQUESTED") or status == "NOT_REQUESTED":
            unrequested += 1
        elif state == "EMPTY_UNCONFIRMED":
            empty += 1
        else:
            other += 1
            if not state.startswith("NO_TARGET_PERIOD_") and state not in {"FETCHED", "RESUMED_VALID"}:
                unknown_request += 1
    total = len(shares)
    return {
        "share_universe_count": total,
        "confirmed_count": confirmed,
        "failed_count": failed,
        "unrequested_count": unrequested,
        "empty_unconfirmed_count": empty,
        "other_unconfirmed_count": other,
        "unconfirmed_count": total - confirmed,
        "unknown_request_count": unknown_request,
        "acquisition_complete": bool(total and not failed and not unrequested and not unknown_request),
        "coverage_complete": bool(total and confirmed == total),
    }
