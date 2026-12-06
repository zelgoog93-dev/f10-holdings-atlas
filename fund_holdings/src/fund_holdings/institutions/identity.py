"""Stable vehicle identity builders for Institution V2.2."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import date

from .models import InstitutionSubtype, VehicleIdentity


class IdentityResolutionError(ValueError):
    """Raised when contract-required identity evidence is missing or invalid."""


_SOCIAL_SUBTYPES = {
    InstitutionSubtype.NATIONAL_SOCIAL_SECURITY_PORTFOLIO,
    InstitutionSubtype.BASIC_PENSION_PORTFOLIO,
    InstitutionSubtype.ENTERPRISE_ANNUITY,
    InstitutionSubtype.OCCUPATIONAL_ANNUITY,
    InstitutionSubtype.PENSION_PRODUCT,
}
_BANK_INSURANCE_SUBTYPES = {
    InstitutionSubtype.BANK_WEALTH_MANAGEMENT_PRODUCT,
    InstitutionSubtype.BANK_PROPRIETARY_OR_STRATEGIC_ACCOUNT,
    InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT,
    InstitutionSubtype.INSURANCE_AM_VERIFIED_INSURANCE_CAPITAL,
    InstitutionSubtype.INSURANCE_AM_THIRD_PARTY_OR_UNKNOWN_CAPITAL,
}
_PRIVATE_SUBTYPES = {
    InstitutionSubtype.PRIVATE_SECURITIES_FUND,
    InstitutionSubtype.PRIVATE_SECURITIES_FOF,
    InstitutionSubtype.PRIVATE_EQUITY_FUND,
    InstitutionSubtype.VENTURE_CAPITAL_FUND,
}
_EMPLOYEE_SUBTYPES = {
    InstitutionSubtype.EMPLOYEE_STOCK_OWNERSHIP_PLAN,
    InstitutionSubtype.EQUITY_INCENTIVE_ACCOUNT,
    InstitutionSubtype.REPURCHASE_OR_OTHER_INTERNAL_ACCOUNT,
}


def _canonical_component(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise IdentityResolutionError(f"{field_name} must be a string")
    normalized = unicodedata.normalize("NFKC", value)
    normalized = re.sub(r"\s+", " ", normalized).strip().casefold()
    if not normalized:
        raise IdentityResolutionError(f"{field_name} must not be blank")
    return normalized


def _exact_external_id(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise IdentityResolutionError(f"{field_name} must not be blank")
    if value != value.strip():
        raise IdentityResolutionError(f"{field_name} must be supplied exactly without surrounding whitespace")
    return value


def _iso_date(value: date | str | None, field_name: str, *, required: bool) -> str:
    if value is None:
        if required:
            raise IdentityResolutionError(f"{field_name} is required")
        return "OPEN"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise IdentityResolutionError(f"{field_name} must be an ISO date") from exc
    raise IdentityResolutionError(f"{field_name} must be a date or ISO date string")


def _hashed_identity(namespace: str, components: tuple[tuple[str, str], ...]) -> VehicleIdentity:
    payload = json.dumps(
        {"namespace": namespace, "components": components},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    prefix = re.sub(r"[^a-z0-9]+", "_", namespace.casefold()).strip("_")
    return VehicleIdentity(
        vehicle_id=f"iv22_{prefix}_{digest}",
        namespace=namespace,
        canonical_components=components,
    )


def build_public_fund_identity(
    product_id: str,
    representative_share_code: str | None = None,
) -> VehicleIdentity:
    """Reuse the exact public V2.1 product ID; never mint a sidecar replacement."""

    exact_product_id = _exact_external_id(product_id, "product_id")
    components = [("product_id", exact_product_id)]
    if representative_share_code is not None:
        components.append(
            ("representative_share_code", _canonical_component(representative_share_code, "representative_share_code"))
        )
    return VehicleIdentity(
        vehicle_id=exact_product_id,
        namespace="PUBLIC_FUND_V21",
        canonical_components=tuple(components),
        reuses_v21_product_id=True,
    )


def build_social_pension_identity(
    subtype: InstitutionSubtype,
    portfolio_or_combination_number: str,
) -> VehicleIdentity:
    if subtype not in _SOCIAL_SUBTYPES:
        raise IdentityResolutionError(f"{subtype.value} is not a social-pension subtype")
    number = _canonical_component(portfolio_or_combination_number, "portfolio_or_combination_number")
    return _hashed_identity(
        f"SOCIAL_PENSION/{subtype.value}",
        (("portfolio_or_combination_number", number),),
    )


def build_bank_insurance_identity(
    subtype: InstitutionSubtype,
    legal_issuer_or_owner: str,
    complete_product_or_account_identifier: str,
) -> VehicleIdentity:
    if subtype not in _BANK_INSURANCE_SUBTYPES:
        raise IdentityResolutionError(f"{subtype.value} is not a bank/insurance subtype")
    issuer = _canonical_component(legal_issuer_or_owner, "legal_issuer_or_owner")
    account = _canonical_component(
        complete_product_or_account_identifier,
        "complete_product_or_account_identifier",
    )
    return _hashed_identity(
        "BANK_INSURANCE_ACCOUNT",
        (("legal_issuer_or_owner", issuer), ("product_or_account_identifier", account)),
    )


def build_private_fund_identity(
    subtype: InstitutionSubtype,
    *,
    official_product_identifier: str | None = None,
    approved_alias_vehicle_id: str | None = None,
    registry_namespace: str = "AMAC",
) -> VehicleIdentity:
    """Build only from official identity or an exact approved alias target."""

    if subtype not in _PRIVATE_SUBTYPES:
        raise IdentityResolutionError(f"{subtype.value} is not a private-fund subtype")
    if official_product_identifier:
        official_id = _exact_external_id(official_product_identifier, "official_product_identifier")
        registry = _canonical_component(registry_namespace, "registry_namespace")
        return _hashed_identity(
            f"PRIVATE_FUND/{registry.upper()}",
            (("official_product_identifier", official_id),),
        )
    if approved_alias_vehicle_id:
        alias_id = _exact_external_id(approved_alias_vehicle_id, "approved_alias_vehicle_id")
        return VehicleIdentity(
            vehicle_id=alias_id,
            namespace="PRIVATE_FUND/APPROVED_ALIAS",
            canonical_components=(("approved_alias_vehicle_id", alias_id),),
        )
    raise IdentityResolutionError(
        "private fund identity requires an official product identifier or exact approved alias vehicle ID"
    )


def build_employee_plan_identity(
    subtype: InstitutionSubtype,
    *,
    issuer_identifier: str,
    normalized_plan_name: str,
    phase_or_tranche: str,
    effective_from: date | str,
    effective_to: date | str | None,
) -> VehicleIdentity:
    if subtype not in _EMPLOYEE_SUBTYPES:
        raise IdentityResolutionError(f"{subtype.value} is not an employee/internal subtype")
    issuer = _canonical_component(issuer_identifier, "issuer_identifier")
    plan_name = _canonical_component(normalized_plan_name, "normalized_plan_name")
    phase = _canonical_component(phase_or_tranche, "phase_or_tranche")
    start = _iso_date(effective_from, "effective_from", required=True)
    end = _iso_date(effective_to, "effective_to", required=False)
    if end != "OPEN" and end < start:
        raise IdentityResolutionError("effective_to must not precede effective_from")
    return _hashed_identity(
        "EMPLOYEE_INTERNAL_PLAN",
        (
            ("issuer_identifier", issuer),
            ("normalized_plan_name", plan_name),
            ("phase_or_tranche", phase),
            ("effective_from", start),
            ("effective_to", end),
        ),
    )


def build_public_fund_id(product_id: str, representative_share_code: str | None = None) -> str:
    return build_public_fund_identity(product_id, representative_share_code).vehicle_id


def build_social_pension_id(subtype: InstitutionSubtype, portfolio_or_combination_number: str) -> str:
    return build_social_pension_identity(subtype, portfolio_or_combination_number).vehicle_id


def build_bank_insurance_id(
    subtype: InstitutionSubtype,
    legal_issuer_or_owner: str,
    complete_product_or_account_identifier: str,
) -> str:
    return build_bank_insurance_identity(
        subtype,
        legal_issuer_or_owner,
        complete_product_or_account_identifier,
    ).vehicle_id


def build_private_fund_id(
    subtype: InstitutionSubtype,
    *,
    official_product_identifier: str | None = None,
    approved_alias_vehicle_id: str | None = None,
    registry_namespace: str = "AMAC",
) -> str:
    return build_private_fund_identity(
        subtype,
        official_product_identifier=official_product_identifier,
        approved_alias_vehicle_id=approved_alias_vehicle_id,
        registry_namespace=registry_namespace,
    ).vehicle_id


def build_employee_plan_id(
    subtype: InstitutionSubtype,
    *,
    issuer_identifier: str,
    normalized_plan_name: str,
    phase_or_tranche: str,
    effective_from: date | str,
    effective_to: date | str | None,
) -> str:
    return build_employee_plan_identity(
        subtype,
        issuer_identifier=issuer_identifier,
        normalized_plan_name=normalized_plan_name,
        phase_or_tranche=phase_or_tranche,
        effective_from=effective_from,
        effective_to=effective_to,
    ).vehicle_id
