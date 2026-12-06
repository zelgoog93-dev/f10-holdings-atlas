"""F10 verification metadata: calibration sources, status mapping, authority config.

F10 evidence is verification metadata only; it never overrides the authoritative
fund-holdings, transition, flow, or price computations.  Which calibration runs are
excluded from a release is declared explicitly in the release TOML
(``[f10].excluded_calibration_run_ids``) — never inferred by substring matching
(the retired ``%454%`` predicate, F-03).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .normalization import config_value

CALIBRATION_SOURCES = (
    "f10_deep_reconciled",
    "local_kept_f10_available",
    "local_kept_f10_summary_only",
    "local_only",
)
CALIBRATION_SOURCE_TO_VERIFICATION_STATUS = {
    "f10_deep_reconciled": "f10_deep_reconciled",
    "local_kept_f10_available": "f10_available",
    "local_kept_f10_summary_only": "f10_summary_only",
    "local_only": "local_only",
}
DEFAULT_VERIFICATION_STATUS = "f10_unclassified"


def verification_status_case_sql(column: str = "calibration_source") -> str:
    """Render the CASE arm mapping calibration_source to f10_verification_status."""

    arms = "\n".join(
        f"                    WHEN '{source}' THEN '{status}'"
        for source, status in CALIBRATION_SOURCE_TO_VERIFICATION_STATUS.items()
    )
    return (
        f"CASE {column}\n{arms}\n"
        f"                    ELSE '{DEFAULT_VERIFICATION_STATUS}'\n"
        "                END"
    )


def load_f10_excluded_calibration_run_ids(config: Any) -> tuple[str, ...]:
    """Resolve explicitly excluded calibration run ids from release config.

    Reads the flat ``f10_excluded_calibration_run_ids`` key first, then the
    nested ``[f10]`` table.  Values are normalized to lowercase to match the
    SQL-side ``lower(coalesce(calibration_run_id, ''))`` predicate.
    """

    direct = config_value(config, "f10_excluded_calibration_run_ids", default=None)
    if direct is None:
        table = config_value(config, "f10", default=None)
        if isinstance(table, Mapping):
            direct = table.get("excluded_calibration_run_ids")
    if direct is None:
        return ()
    if not isinstance(direct, (list, tuple)) or isinstance(direct, str):
        raise ValueError("f10.excluded_calibration_run_ids must be a list of strings")
    if not all(isinstance(value, str) for value in direct):
        raise ValueError("f10.excluded_calibration_run_ids must be a list of strings")
    return tuple(value.strip().lower() for value in direct if value.strip())
