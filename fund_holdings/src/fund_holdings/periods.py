"""Single authority for the formal release period grid (P1-5).

Every FORMAL_PERIODS/STANDARD_PERIODS copy across the package derives from this
module.  The grid runs from the comparison baseline through the formal maximum
period end, inclusive, at calendar quarter ends.
"""

from __future__ import annotations

from datetime import date

COMPARISON_BASELINE = date(2022, 12, 31)
FORMAL_MAX_PERIOD_END = date(2026, 3, 31)


def quarter_ends(start: date = COMPARISON_BASELINE, end: date = FORMAL_MAX_PERIOD_END) -> tuple[date, ...]:
    """Calendar quarter ends from start through end, both inclusive and grid-aligned."""

    values = []
    for year in range(start.year, end.year + 1):
        for month, day in ((3, 31), (6, 30), (9, 30), (12, 31)):
            value = date(year, month, day)
            if start <= value <= end:
                values.append(value)
    if not values or values[0] != start or values[-1] != end:
        raise ValueError("period grid bounds must be calendar quarter ends")
    return tuple(values)


FORMAL_PERIOD_ENDS: tuple[date, ...] = quarter_ends()


def as_iso(value: date) -> str:
    return value.isoformat()


def as_compact(value: date) -> str:
    return value.strftime("%Y%m%d")


def quarter_label(value: date) -> str:
    return f"{value.year}Q{(value.month - 1) // 3 + 1}"


FORMAL_PERIODS_ISO: tuple[str, ...] = tuple(as_iso(value) for value in FORMAL_PERIOD_ENDS)
FORMAL_PERIODS_COMPACT: tuple[str, ...] = tuple(as_compact(value) for value in FORMAL_PERIOD_ENDS)
FORMAL_QUARTER_LABELS: tuple[str, ...] = tuple(quarter_label(value) for value in FORMAL_PERIOD_ENDS)
