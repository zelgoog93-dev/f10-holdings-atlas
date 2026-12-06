"""Deterministic beneficial-vehicle classifier for Institution V2.2."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Iterable

from .aliases import AliasLookupStatus, AliasRegistry, load_default_alias_registry
from .identity import (
    IdentityResolutionError,
    build_bank_insurance_identity,
    build_employee_plan_identity,
    build_private_fund_identity,
    build_public_fund_identity,
    build_social_pension_identity,
)
from .models import (
    CLASSIFIER_RULE_VERSION,
    ClassificationConfidence,
    ClassificationResult,
    IdentityContext,
    InstitutionSubtype,
    ManualVerification,
    ParsedHolderName,
    PartyRole,
    RegistryMatch,
    ReviewQueueEntry,
    RoleAssignment,
    VehicleIdentity,
    taxonomy_entry,
)
from .parser import normalize_holder_name, parse_holder_name


@dataclass(frozen=True, slots=True)
class _StructuralMatch:
    subtype: InstitutionSubtype
    rule_id: str


_PRIVATE_SUBTYPES = {
    InstitutionSubtype.PRIVATE_SECURITIES_FUND,
    InstitutionSubtype.PRIVATE_SECURITIES_FOF,
    InstitutionSubtype.PRIVATE_EQUITY_FUND,
    InstitutionSubtype.VENTURE_CAPITAL_FUND,
}
_BANK_INSURANCE_SUBTYPES = {
    InstitutionSubtype.BANK_WEALTH_MANAGEMENT_PRODUCT,
    InstitutionSubtype.BANK_PROPRIETARY_OR_STRATEGIC_ACCOUNT,
    InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT,
    InstitutionSubtype.INSURANCE_AM_VERIFIED_INSURANCE_CAPITAL,
    InstitutionSubtype.INSURANCE_AM_THIRD_PARTY_OR_UNKNOWN_CAPITAL,
}
_EMPLOYEE_SUBTYPES = {
    InstitutionSubtype.EMPLOYEE_STOCK_OWNERSHIP_PLAN,
    InstitutionSubtype.EQUITY_INCENTIVE_ACCOUNT,
    InstitutionSubtype.REPURCHASE_OR_OTHER_INTERNAL_ACCOUNT,
}
_SOCIAL_SUBTYPES = {
    InstitutionSubtype.NATIONAL_SOCIAL_SECURITY_PORTFOLIO,
    InstitutionSubtype.BASIC_PENSION_PORTFOLIO,
    InstitutionSubtype.ENTERPRISE_ANNUITY,
    InstitutionSubtype.OCCUPATIONAL_ANNUITY,
    InstitutionSubtype.PENSION_PRODUCT,
}


def _as_date(value: date | str | None, field_name: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{field_name} must be an ISO date") from exc
    raise ValueError(f"{field_name} must be a date or ISO date string")


def _is_effective(
    effective_from: date | None,
    effective_to: date | None,
    as_of: date | None,
) -> bool:
    if as_of is None:
        return effective_from is None and effective_to is None
    return (effective_from is None or effective_from <= as_of) and (
        effective_to is None or as_of <= effective_to
    )


def _dedupe_roles(*groups: Iterable[RoleAssignment]) -> tuple[RoleAssignment, ...]:
    result: list[RoleAssignment] = []
    seen: set[tuple[PartyRole, str, str | None]] = set()
    for group in groups:
        for assignment in group:
            key = (assignment.role, assignment.party_name, assignment.party_id)
            if key not in seen:
                seen.add(key)
                result.append(assignment)
    return tuple(result)


def _match_structural(parsed: ParsedHolderName, context: IdentityContext) -> _StructuralMatch | None:
    name = parsed.vehicle_name

    if "员工持股计划" in name:
        return _StructuralMatch(InstitutionSubtype.EMPLOYEE_STOCK_OWNERSHIP_PLAN, "employee_stock_plan")
    if "股权激励" in name:
        return _StructuralMatch(InstitutionSubtype.EQUITY_INCENTIVE_ACCOUNT, "equity_incentive")
    if re.search(r"(?:回购专用|回购专户|回购账户|股份回购)", name):
        return _StructuralMatch(
            InstitutionSubtype.REPURCHASE_OR_OTHER_INTERNAL_ACCOUNT,
            "issuer_repurchase_account",
        )

    if re.search(r"全国(?:社会保障|社保)基金(?:理事会)?[^-]*组合", name):
        return _StructuralMatch(
            InstitutionSubtype.NATIONAL_SOCIAL_SECURITY_PORTFOLIO,
            "national_social_security_portfolio",
        )
    if re.search(r"基本养老保险基金[^-]*组合", name):
        return _StructuralMatch(InstitutionSubtype.BASIC_PENSION_PORTFOLIO, "basic_pension_portfolio")
    if "企业年金" in name:
        return _StructuralMatch(InstitutionSubtype.ENTERPRISE_ANNUITY, "enterprise_annuity")
    if "职业年金" in name:
        return _StructuralMatch(InstitutionSubtype.OCCUPATIONAL_ANNUITY, "occupational_annuity")
    if "养老金产品" in name:
        return _StructuralMatch(InstitutionSubtype.PENSION_PRODUCT, "pension_product")

    if re.search(r"私募证券(?:投资)?基金", name) and re.search(r"fof|基金中基金", name, re.IGNORECASE):
        return _StructuralMatch(InstitutionSubtype.PRIVATE_SECURITIES_FOF, "private_securities_fof")
    if re.search(r"私募证券(?:投资)?基金", name):
        return _StructuralMatch(InstitutionSubtype.PRIVATE_SECURITIES_FUND, "private_securities_fund")
    if re.search(r"私募股权(?:投资)?基金|股权投资基金", name):
        return _StructuralMatch(InstitutionSubtype.PRIVATE_EQUITY_FUND, "private_equity_fund")
    if re.search(r"创业投资基金|创投基金", name):
        return _StructuralMatch(InstitutionSubtype.VENTURE_CAPITAL_FUND, "venture_capital_fund")

    public_marker = re.search(r"公募基金|证券投资基金|etf|交易型开放式", name, re.IGNORECASE)
    if public_marker:
        if re.search(r"etf|交易型开放式|指数", name, re.IGNORECASE):
            return _StructuralMatch(InstitutionSubtype.INDEX_ETF_PUBLIC_FUND, "index_etf_public_fund")
        if re.search(r"主动|股票型|混合型|权益", name):
            return _StructuralMatch(InstitutionSubtype.ACTIVE_PUBLIC_FUND, "active_public_fund")
        return _StructuralMatch(InstitutionSubtype.OTHER_PUBLIC_FUND, "other_public_fund")

    insurance_am = re.search(r"保险资产管理|保险资管|保险资产管理产品", name)
    if insurance_am:
        if context.verified_insurance_capital or re.search(r"保险自有资金|保险资金", name):
            return _StructuralMatch(
                InstitutionSubtype.INSURANCE_AM_VERIFIED_INSURANCE_CAPITAL,
                "insurance_am_verified_insurance_capital",
            )
        return _StructuralMatch(
            InstitutionSubtype.INSURANCE_AM_THIRD_PARTY_OR_UNKNOWN_CAPITAL,
            "insurance_am_unknown_capital",
        )
    if re.search(r"保险(?:股份)?有限公司|保险公司", name) and re.search(
        r"传统|万能|分红|普通保险产品|自有资金|保险账户", name
    ):
        return _StructuralMatch(InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT, "insurance_own_funds")

    if re.search(r"银行理财|理财产品|理财计划", name):
        return _StructuralMatch(InstitutionSubtype.BANK_WEALTH_MANAGEMENT_PRODUCT, "bank_wealth_management")
    if "银行" in name and re.search(r"自营|战略配售|战略投资", name):
        return _StructuralMatch(
            InstitutionSubtype.BANK_PROPRIETARY_OR_STRATEGIC_ACCOUNT,
            "bank_proprietary_strategic",
        )

    if re.search(r"基金专户|特定客户资产管理计划", name):
        subtype = (
            InstitutionSubtype.ACTIVE_FUND_SEGREGATED_ACCOUNT
            if context.verified_active_management or re.search(r"主动|股票|权益", name)
            else InstitutionSubtype.FUND_SEGREGATED_ACCOUNT
        )
        return _StructuralMatch(subtype, "fund_segregated_account")
    if re.search(r"(?:集合|定向|单一)?资产管理计划|券商资管", name):
        subtype = (
            InstitutionSubtype.ACTIVE_BROKER_ASSET_MANAGEMENT_PLAN
            if context.verified_active_management or re.search(r"主动|股票|权益", name)
            else InstitutionSubtype.BROKER_ASSET_MANAGEMENT_PLAN
        )
        return _StructuralMatch(subtype, "broker_asset_management_plan")
    if re.search(r"信托计划|资金信托", name):
        return _StructuralMatch(InstitutionSubtype.TRUST_PLAN, "trust_plan")
    if re.search(r"rqfii|qfii", name, re.IGNORECASE):
        return _StructuralMatch(InstitutionSubtype.QFII_RQFII, "qfii_rqfii")
    if re.search(r"主权财富|国家投资公司|国有资本投资", name):
        return _StructuralMatch(
            InstitutionSubtype.SOVEREIGN_STATE_INVESTMENT_INSTITUTION,
            "sovereign_state_investment",
        )

    if re.search(r"香港中央结算|证券登记结算", name):
        return _StructuralMatch(InstitutionSubtype.REGISTRATION_ACCOUNT, "registration_account")
    if re.search(r"名义持有人|代理人账户|代理人有限公司", name):
        return _StructuralMatch(InstitutionSubtype.NOMINEE, "nominee")
    if re.search(r"托管人|托管银行|托管账户|托管专户", name):
        return _StructuralMatch(InstitutionSubtype.CUSTODIAN, "custodian_only")
    if re.search(r"受托人|受托机构", name):
        return _StructuralMatch(InstitutionSubtype.TRUSTEE, "trustee_only")
    return None


def _party_from_segments(parsed: ParsedHolderName, marker: str) -> str | None:
    if parsed.segments and marker in parsed.segments[0]:
        return parsed.segments[0]
    return None


def _employee_issuer(parsed: ParsedHolderName, context: IdentityContext) -> str | None:
    if context.issuer_identifier:
        return normalize_holder_name(context.issuer_identifier)
    match = re.match(
        r"(?P<issuer>.+?(?:股份有限公司|有限责任公司|有限公司|公司))"
        r"(?:第[0-9一二三四五六七八九十百千万零〇两]+(?:期|批|次))?.*"
        r"(?:员工持股计划|股权激励|回购)",
        parsed.vehicle_name,
    )
    return match.group("issuer") if match else None


def _roles_for_structural(
    parsed: ParsedHolderName,
    subtype: InstitutionSubtype,
    context: IdentityContext,
) -> tuple[RoleAssignment, ...]:
    roles = list(parsed.explicit_roles)
    if subtype is InstitutionSubtype.NATIONAL_SOCIAL_SECURITY_PORTFOLIO:
        roles.append(RoleAssignment(PartyRole.BENEFICIAL_OWNER, "全国社会保障基金理事会"))
    elif subtype is InstitutionSubtype.BASIC_PENSION_PORTFOLIO:
        roles.append(RoleAssignment(PartyRole.BENEFICIAL_OWNER, "基本养老保险基金"))
    elif subtype in _EMPLOYEE_SUBTYPES:
        issuer = _employee_issuer(parsed, context)
        if issuer:
            roles.append(RoleAssignment(PartyRole.SPONSOR, issuer))
    elif subtype in {
        InstitutionSubtype.BANK_PROPRIETARY_OR_STRATEGIC_ACCOUNT,
        InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT,
    }:
        owner = context.legal_issuer or _party_from_segments(parsed, "银行") or _party_from_segments(parsed, "保险")
        if owner:
            roles.append(RoleAssignment(PartyRole.BENEFICIAL_OWNER, normalize_holder_name(owner)))
    elif subtype is InstitutionSubtype.CUSTODIAN:
        roles.append(RoleAssignment(PartyRole.CUSTODIAN, parsed.vehicle_name))
    elif subtype is InstitutionSubtype.TRUSTEE:
        roles.append(RoleAssignment(PartyRole.TRUSTEE, parsed.vehicle_name))
    elif subtype in {InstitutionSubtype.NOMINEE, InstitutionSubtype.REGISTRATION_ACCOUNT}:
        roles.append(RoleAssignment(PartyRole.NOMINEE, parsed.vehicle_name))
    return _dedupe_roles(roles)


def _social_identity_key(parsed: ParsedHolderName, subtype: InstitutionSubtype) -> str:
    patterns = {
        InstitutionSubtype.NATIONAL_SOCIAL_SECURITY_PORTFOLIO: (
            r"全国(?:社会保障|社保)基金(?:理事会)?(?P<number>[^-]*?组合)"
        ),
        InstitutionSubtype.BASIC_PENSION_PORTFOLIO: r"基本养老保险基金(?P<number>[^-]*?组合)",
    }
    pattern = patterns.get(subtype)
    if pattern:
        match = re.search(pattern, parsed.vehicle_name)
        if match:
            return match.group("number")
    return parsed.vehicle_name


def _derived_issuer_and_account(parsed: ParsedHolderName) -> tuple[str | None, str | None]:
    if len(parsed.segments) < 2:
        return None, None
    return parsed.segments[0], "-".join(parsed.segments[1:])


def _build_structural_identity(
    parsed: ParsedHolderName,
    subtype: InstitutionSubtype,
    context: IdentityContext,
) -> VehicleIdentity | None:
    try:
        if subtype in {
            InstitutionSubtype.ACTIVE_PUBLIC_FUND,
            InstitutionSubtype.INDEX_ETF_PUBLIC_FUND,
            InstitutionSubtype.OTHER_PUBLIC_FUND,
        }:
            if not context.public_fund_product_id:
                return None
            return build_public_fund_identity(
                context.public_fund_product_id,
                context.representative_share_code,
            )
        if subtype in _SOCIAL_SUBTYPES:
            return build_social_pension_identity(subtype, _social_identity_key(parsed, subtype))
        if subtype in _BANK_INSURANCE_SUBTYPES:
            derived_issuer, derived_account = _derived_issuer_and_account(parsed)
            issuer = context.legal_issuer or derived_issuer
            account = context.account_identifier or derived_account
            if not issuer or not account:
                return None
            return build_bank_insurance_identity(subtype, issuer, account)
        if subtype in _PRIVATE_SUBTYPES:
            if not (context.official_product_identifier or context.approved_alias_vehicle_id):
                return None
            return build_private_fund_identity(
                subtype,
                official_product_identifier=context.official_product_identifier,
                approved_alias_vehicle_id=context.approved_alias_vehicle_id,
            )
        if subtype in _EMPLOYEE_SUBTYPES:
            issuer = context.issuer_identifier or _employee_issuer(parsed, context)
            phase = context.phase or parsed.phase
            if not issuer or not phase or context.effective_from is None:
                return None
            return build_employee_plan_identity(
                subtype,
                issuer_identifier=issuer,
                normalized_plan_name=parsed.vehicle_name,
                phase_or_tranche=phase,
                effective_from=context.effective_from,
                effective_to=context.effective_to,
            )
    except IdentityResolutionError:
        return None
    return None


def _classified_result(
    parsed: ParsedHolderName,
    *,
    canonical_name: str,
    subtype: InstitutionSubtype,
    confidence: ClassificationConfidence,
    roles: tuple[RoleAssignment, ...],
    vehicle_identity: VehicleIdentity | None,
    rule_id: str,
    evidence_source: str,
    effective_from: date | None = None,
    effective_to: date | None = None,
    review_reason_codes: tuple[str, ...] = (),
    provider_type: str | None = None,
) -> ClassificationResult:
    entry = taxonomy_entry(subtype)
    review = (
        ReviewQueueEntry(
            raw_holder_name=parsed.raw_name,
            normalized_holder_name=parsed.normalized_name,
            reason_codes=review_reason_codes,
            provider_type=provider_type,
        )
        if review_reason_codes
        else None
    )
    return ClassificationResult(
        raw_holder_name=parsed.raw_name,
        normalized_holder_name=parsed.normalized_name,
        canonical_vehicle_name=canonical_name,
        top_class=entry.top_class,
        subtype=subtype,
        confidence=confidence,
        rollup_flags=entry.flags,
        roles=roles,
        vehicle_identity=vehicle_identity,
        rule_id=rule_id,
        rule_version=CLASSIFIER_RULE_VERSION,
        evidence_source=evidence_source,
        effective_from=effective_from,
        effective_to=effective_to,
        manual_review_required=bool(review_reason_codes),
        review_queue_entry=review,
    )


def _unclassified_result(
    parsed: ParsedHolderName,
    reason_codes: list[str],
    *,
    provider_type: str | None,
    fuzzy_candidates: tuple[str, ...],
) -> ClassificationResult:
    if not reason_codes:
        reason_codes.append("NO_DETERMINISTIC_MATCH")
    review = ReviewQueueEntry(
        raw_holder_name=parsed.raw_name,
        normalized_holder_name=parsed.normalized_name,
        reason_codes=tuple(dict.fromkeys(reason_codes)),
        fuzzy_candidates=fuzzy_candidates,
        provider_type=provider_type,
    )
    entry = taxonomy_entry(InstitutionSubtype.UNKNOWN)
    return ClassificationResult(
        raw_holder_name=parsed.raw_name,
        normalized_holder_name=parsed.normalized_name,
        canonical_vehicle_name=None,
        top_class=entry.top_class,
        subtype=InstitutionSubtype.UNKNOWN,
        confidence=ClassificationConfidence.UNCLASSIFIED,
        rollup_flags=entry.flags,
        roles=parsed.explicit_roles,
        vehicle_identity=None,
        rule_id="unclassified",
        rule_version=CLASSIFIER_RULE_VERSION,
        evidence_source="review_queue",
        manual_review_required=True,
        review_queue_entry=review,
    )


def classify_holder_name(
    raw_holder_name: str | None,
    *,
    as_of: date | str | None = None,
    alias_registry: AliasRegistry | None = None,
    registry_match: RegistryMatch | None = None,
    manual_verification: ManualVerification | None = None,
    identity_context: IdentityContext | None = None,
    provider_type: str | None = None,
    fuzzy_candidates: Iterable[str] = (),
) -> ClassificationResult:
    """Classify one holder without allowing provider or fuzzy guesses to publish."""

    parsed = parse_holder_name(raw_holder_name)
    lookup_date = _as_date(as_of, "as_of")
    context = identity_context or IdentityContext()
    fuzzy = tuple(dict.fromkeys(normalize_holder_name(value) for value in fuzzy_candidates if value))
    pending_review_reasons: list[str] = []

    if not parsed.normalized_name:
        return _unclassified_result(
            parsed,
            ["BLANK_HOLDER_NAME"],
            provider_type=provider_type,
            fuzzy_candidates=fuzzy,
        )

    if registry_match is not None:
        if _is_effective(registry_match.effective_from, registry_match.effective_to, lookup_date):
            return _classified_result(
                parsed,
                canonical_name=registry_match.canonical_name,
                subtype=registry_match.subtype,
                confidence=ClassificationConfidence.EXACT_REGISTRY,
                roles=_dedupe_roles(parsed.explicit_roles, registry_match.roles),
                vehicle_identity=registry_match.vehicle_identity,
                rule_id="exact_official_registry_identifier",
                evidence_source=registry_match.evidence_source,
                effective_from=registry_match.effective_from,
                effective_to=registry_match.effective_to,
            )
        pending_review_reasons.append("REGISTRY_MATCH_OUTSIDE_EFFECTIVE_RANGE")

    aliases = alias_registry if alias_registry is not None else load_default_alias_registry()
    alias_lookup = aliases.resolve(parsed.normalized_name, lookup_date)
    if alias_lookup.status is AliasLookupStatus.EXACT:
        assert alias_lookup.record is not None
        record = alias_lookup.record
        return _classified_result(
            parsed,
            canonical_name=record.canonical_name,
            subtype=record.subtype,
            confidence=ClassificationConfidence.EXACT_ALIAS,
            roles=_dedupe_roles(parsed.explicit_roles, record.roles),
            vehicle_identity=record.vehicle_identity,
            rule_id="exact_approved_alias",
            evidence_source=record.evidence_source,
            effective_from=record.effective_from,
            effective_to=record.effective_to,
        )
    if alias_lookup.status is AliasLookupStatus.DATE_REQUIRED:
        pending_review_reasons.append("ALIAS_AS_OF_REQUIRED")
    elif alias_lookup.status is AliasLookupStatus.OUTSIDE_EFFECTIVE_RANGE:
        pending_review_reasons.append("ALIAS_OUTSIDE_EFFECTIVE_RANGE")

    structural = _match_structural(parsed, context)
    if structural is not None:
        identity = _build_structural_identity(parsed, structural.subtype, context)
        structural_review: tuple[str, ...] = ()
        if structural.subtype in _PRIVATE_SUBTYPES and identity is None:
            structural_review = ("PRIVATE_FUND_REGISTRY_ID_REQUIRED",)
        return _classified_result(
            parsed,
            canonical_name=parsed.vehicle_name,
            subtype=structural.subtype,
            confidence=ClassificationConfidence.RULE_HIGH,
            roles=_roles_for_structural(parsed, structural.subtype, context),
            vehicle_identity=identity,
            rule_id=structural.rule_id,
            evidence_source="holder_name_structural_rule",
            review_reason_codes=structural_review,
            provider_type=provider_type,
        )

    if provider_type:
        pending_review_reasons.append("PROVIDER_TYPE_SUPPORT_ONLY")

    if manual_verification is not None:
        if _is_effective(manual_verification.effective_from, manual_verification.effective_to, lookup_date):
            return _classified_result(
                parsed,
                canonical_name=manual_verification.canonical_name,
                subtype=manual_verification.subtype,
                confidence=ClassificationConfidence.MANUAL_VERIFIED,
                roles=_dedupe_roles(parsed.explicit_roles, manual_verification.roles),
                vehicle_identity=manual_verification.vehicle_identity,
                rule_id="manual_verification",
                evidence_source=manual_verification.evidence_source,
                effective_from=manual_verification.effective_from,
                effective_to=manual_verification.effective_to,
            )
        pending_review_reasons.append("MANUAL_VERIFICATION_OUTSIDE_EFFECTIVE_RANGE")

    if fuzzy:
        pending_review_reasons.append("FUZZY_MATCH_REVIEW_ONLY")
    pending_review_reasons.append("NO_DETERMINISTIC_MATCH")
    return _unclassified_result(
        parsed,
        pending_review_reasons,
        provider_type=provider_type,
        fuzzy_candidates=fuzzy,
    )


def collect_review_queue(results: Iterable[ClassificationResult]) -> tuple[ReviewQueueEntry, ...]:
    return tuple(result.review_queue_entry for result in results if result.review_queue_entry is not None)
