"""Versioned canonical holder-name normalization (P1-5).

The canonical normalizer (NORMALIZER_VERSION = "holder-name-v2") is the former
institutions/parser.py implementation, promoted so every consumer shares one
identity key: NFKC + dash-family/full-width punctuation translation + whitespace
folding + casefold + separator-spacing removal.

``legacy_normalize_holder_name`` preserves the retired V2.1 company_tracking key
(NFKC + whitespace folding + casefold only) so the persisted mapping table
(data/reference/holder_name_key_mapping_v1_v2.csv) can reconcile evidence keyed
before the unification.  New code must not call it.
"""

from __future__ import annotations

import re
import unicodedata

NORMALIZER_VERSION = "holder-name-v2"

_PUNCTUATION_TRANSLATION = str.maketrans(
    {
        "—": "-",
        "–": "-",
        "−": "-",
        "‐": "-",
        "‑": "-",
        "﹣": "-",
        "：": ":",
        "，": ",",
        "；": ";",
    }
)


def normalize_holder_name(raw_name: str | None) -> str:
    """Canonical identity key: normalize presentation noise, keep identity words."""

    normalized = unicodedata.normalize("NFKC", raw_name or "").translate(_PUNCTUATION_TRANSLATION)
    normalized = re.sub(r"\s+", " ", normalized).strip().casefold()
    normalized = re.sub(r"\s*([-:,;/])\s*", r"\1", normalized)
    return normalized


def legacy_normalize_holder_name(value: str | None) -> str | None:
    """Retired V2.1 company_tracking key, kept for mapping-table reconciliation only."""

    if value is None:
        return None
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip().casefold()
