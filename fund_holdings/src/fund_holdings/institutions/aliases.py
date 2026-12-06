"""Exact, effective-dated holder aliases for Institution V2.2."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from .models import InstitutionSubtype, PartyRole, RoleAssignment, VehicleIdentity, taxonomy_entry
from .parser import normalize_holder_name


DEFAULT_ALIAS_SEED_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "reference" / "institution_alias_seed.json"
)


class AliasRegistryError(ValueError):
    """Raised for malformed or ambiguous approved alias data."""


class AliasLookupStatus(StrEnum):
    EXACT = "EXACT"
    NOT_FOUND = "NOT_FOUND"
    DATE_REQUIRED = "DATE_REQUIRED"
    OUTSIDE_EFFECTIVE_RANGE = "OUTSIDE_EFFECTIVE_RANGE"


@dataclass(frozen=True, slots=True)
class AliasRecord:
    alias: str
    canonical_name: str
    subtype: InstitutionSubtype
    vehicle_identity: VehicleIdentity | None = None
    roles: tuple[RoleAssignment, ...] = ()
    effective_from: date | None = None
    effective_to: date | None = None
    evidence_source: str = "approved_alias"

    def __post_init__(self) -> None:
        if not normalize_holder_name(self.alias):
            raise AliasRegistryError("alias must not be blank")
        if not normalize_holder_name(self.canonical_name):
            raise AliasRegistryError("canonical_name must not be blank")
        if self.effective_from and self.effective_to and self.effective_to < self.effective_from:
            raise AliasRegistryError("alias effective_to must not precede effective_from")
        if taxonomy_entry(self.subtype).flags.is_count_eligible and self.vehicle_identity is None:
            raise AliasRegistryError("count-eligible alias requires a canonical vehicle identity")

    @property
    def normalized_alias(self) -> str:
        return normalize_holder_name(self.alias)


@dataclass(frozen=True, slots=True)
class AliasLookup:
    status: AliasLookupStatus
    record: AliasRecord | None = None


def _as_date(value: date | str | None, field_name: str) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise AliasRegistryError(f"{field_name} must be an ISO date") from exc
    raise AliasRegistryError(f"{field_name} must be a date or ISO date string")


def _overlaps(left: AliasRecord, right: AliasRecord) -> bool:
    left_start = left.effective_from or date.min
    left_end = left.effective_to or date.max
    right_start = right.effective_from or date.min
    right_end = right.effective_to or date.max
    return left_start <= right_end and right_start <= left_end


class AliasRegistry:
    """Immutable exact-match registry that rejects overlapping alias intervals."""

    def __init__(self, records: tuple[AliasRecord, ...] | list[AliasRecord] = ()) -> None:
        grouped: dict[str, list[AliasRecord]] = defaultdict(list)
        for record in records:
            normalized = record.normalized_alias
            for existing in grouped[normalized]:
                if _overlaps(existing, record):
                    raise AliasRegistryError(
                        f"overlapping effective intervals for exact alias {record.alias!r}"
                    )
            grouped[normalized].append(record)
        self._records = {
            alias: tuple(
                sorted(values, key=lambda item: (item.effective_from or date.min, item.effective_to or date.max))
            )
            for alias, values in grouped.items()
        }

    @property
    def records(self) -> tuple[AliasRecord, ...]:
        return tuple(record for records in self._records.values() for record in records)

    def resolve(self, alias: str, as_of: date | str | None = None) -> AliasLookup:
        records = self._records.get(normalize_holder_name(alias), ())
        if not records:
            return AliasLookup(AliasLookupStatus.NOT_FOUND)
        lookup_date = _as_date(as_of, "as_of")
        if lookup_date is None:
            unbounded = [record for record in records if record.effective_from is None and record.effective_to is None]
            if len(unbounded) == 1:
                return AliasLookup(AliasLookupStatus.EXACT, unbounded[0])
            return AliasLookup(AliasLookupStatus.DATE_REQUIRED)
        matches = [
            record
            for record in records
            if (record.effective_from is None or record.effective_from <= lookup_date)
            and (record.effective_to is None or lookup_date <= record.effective_to)
        ]
        if not matches:
            return AliasLookup(AliasLookupStatus.OUTSIDE_EFFECTIVE_RANGE)
        if len(matches) != 1:
            raise AliasRegistryError(f"ambiguous effective alias {alias!r} at {lookup_date.isoformat()}")
        return AliasLookup(AliasLookupStatus.EXACT, matches[0])

    def lookup(self, alias: str, as_of: date | str | None = None) -> AliasRecord | None:
        return self.resolve(alias, as_of).record


def _required_columns(fieldnames: list[str] | None) -> None:
    required = {
        "alias",
        "canonical_name",
        "subtype",
        "vehicle_id",
        "role",
        "party_name",
        "effective_from",
        "effective_to",
        "evidence_source",
    }
    missing = required.difference(fieldnames or ())
    if missing:
        raise AliasRegistryError(f"alias CSV missing columns: {sorted(missing)}")


def load_alias_registry(path: str | Path) -> AliasRegistry:
    """Load an exact alias seed (JSON or CSV), combining repeated role rows for one target."""

    resolved = Path(path)
    grouped: dict[tuple[object, ...], tuple[AliasRecord, list[RoleAssignment]]] = {}
    if resolved.suffix.lower() == ".json":
        raw_rows = json.loads(resolved.read_text(encoding="utf-8"))
        if not isinstance(raw_rows, list) or not all(isinstance(item, dict) for item in raw_rows):
            raise AliasRegistryError("alias JSON must be a list of objects")
        rows: list[dict[str, str]] = [
            {str(k): "" if v is None else str(v) for k, v in item.items()} for item in raw_rows
        ]
        if rows:
            _required_columns(list(rows[0].keys()))
        enumerated = list(enumerate(rows, start=1))
    else:
        with resolved.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            _required_columns(reader.fieldnames)
            enumerated = list(enumerate(reader, start=2))

    for line_number, row in enumerated:
        try:
            subtype = InstitutionSubtype(row["subtype"].strip())
            effective_from = _as_date(row["effective_from"].strip(), "effective_from")
            effective_to = _as_date(row["effective_to"].strip(), "effective_to")
            vehicle_id = row["vehicle_id"].strip()
            identity = (
                VehicleIdentity(
                    vehicle_id=vehicle_id,
                    namespace="APPROVED_ALIAS",
                    canonical_components=(("approved_alias_vehicle_id", vehicle_id),),
                )
                if vehicle_id
                else None
            )
            record = AliasRecord(
                alias=row["alias"],
                canonical_name=row["canonical_name"],
                subtype=subtype,
                vehicle_identity=identity,
                effective_from=effective_from,
                effective_to=effective_to,
                evidence_source=row["evidence_source"].strip() or "approved_alias",
            )
            role_text = row["role"].strip()
            party_name = normalize_holder_name(row["party_name"])
            if bool(role_text) != bool(party_name):
                raise AliasRegistryError("role and party_name must be supplied together")
            role = RoleAssignment(PartyRole(role_text), party_name) if role_text else None
        except (KeyError, ValueError) as exc:
            raise AliasRegistryError(f"invalid alias CSV row {line_number}: {exc}") from exc

        key = (
            record.normalized_alias,
            normalize_holder_name(record.canonical_name),
            record.subtype,
            record.vehicle_identity.vehicle_id if record.vehicle_identity else None,
            record.effective_from,
            record.effective_to,
            record.evidence_source,
        )
        if key not in grouped:
            grouped[key] = (record, [])
        if role and role not in grouped[key][1]:
            grouped[key][1].append(role)

    records = [replace(record, roles=tuple(roles)) for record, roles in grouped.values()]
    return AliasRegistry(records)


@lru_cache(maxsize=1)
def load_default_alias_registry() -> AliasRegistry:
    if not DEFAULT_ALIAS_SEED_PATH.is_file():
        return AliasRegistry()
    return load_alias_registry(DEFAULT_ALIAS_SEED_PATH)
