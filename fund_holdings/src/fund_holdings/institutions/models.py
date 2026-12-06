"""Institution V2.2 taxonomy types and contract truth table."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping


CLASSIFIER_RULE_VERSION = "institution-v2.2.0"


class InstitutionTopClass(StrEnum):
    PUBLIC_FUND = "PUBLIC_FUND"
    SOCIAL_PENSION = "SOCIAL_PENSION"
    BANK_INSURANCE = "BANK_INSURANCE"
    PRIVATE_FUND = "PRIVATE_FUND"
    EMPLOYEE_INTERNAL = "EMPLOYEE_INTERNAL"
    OTHER_PROFESSIONAL = "OTHER_PROFESSIONAL"
    NOMINEE_CHANNEL = "NOMINEE_CHANNEL"
    UNCLASSIFIED = "UNCLASSIFIED"


class InstitutionSubtype(StrEnum):
    ACTIVE_PUBLIC_FUND = "ACTIVE_PUBLIC_FUND"
    INDEX_ETF_PUBLIC_FUND = "INDEX_ETF_PUBLIC_FUND"
    OTHER_PUBLIC_FUND = "OTHER_PUBLIC_FUND"
    NATIONAL_SOCIAL_SECURITY_PORTFOLIO = "NATIONAL_SOCIAL_SECURITY_PORTFOLIO"
    BASIC_PENSION_PORTFOLIO = "BASIC_PENSION_PORTFOLIO"
    ENTERPRISE_ANNUITY = "ENTERPRISE_ANNUITY"
    OCCUPATIONAL_ANNUITY = "OCCUPATIONAL_ANNUITY"
    PENSION_PRODUCT = "PENSION_PRODUCT"
    BANK_WEALTH_MANAGEMENT_PRODUCT = "BANK_WEALTH_MANAGEMENT_PRODUCT"
    BANK_PROPRIETARY_OR_STRATEGIC_ACCOUNT = "BANK_PROPRIETARY_OR_STRATEGIC_ACCOUNT"
    INSURANCE_OWN_FUNDS_ACCOUNT = "INSURANCE_OWN_FUNDS_ACCOUNT"
    INSURANCE_AM_VERIFIED_INSURANCE_CAPITAL = "INSURANCE_AM_VERIFIED_INSURANCE_CAPITAL"
    INSURANCE_AM_THIRD_PARTY_OR_UNKNOWN_CAPITAL = "INSURANCE_AM_THIRD_PARTY_OR_UNKNOWN_CAPITAL"
    PRIVATE_SECURITIES_FUND = "PRIVATE_SECURITIES_FUND"
    PRIVATE_SECURITIES_FOF = "PRIVATE_SECURITIES_FOF"
    PRIVATE_EQUITY_FUND = "PRIVATE_EQUITY_FUND"
    VENTURE_CAPITAL_FUND = "VENTURE_CAPITAL_FUND"
    ACTIVE_BROKER_ASSET_MANAGEMENT_PLAN = "ACTIVE_BROKER_ASSET_MANAGEMENT_PLAN"
    BROKER_ASSET_MANAGEMENT_PLAN = "BROKER_ASSET_MANAGEMENT_PLAN"
    ACTIVE_FUND_SEGREGATED_ACCOUNT = "ACTIVE_FUND_SEGREGATED_ACCOUNT"
    FUND_SEGREGATED_ACCOUNT = "FUND_SEGREGATED_ACCOUNT"
    TRUST_PLAN = "TRUST_PLAN"
    QFII_RQFII = "QFII_RQFII"
    SOVEREIGN_STATE_INVESTMENT_INSTITUTION = "SOVEREIGN_STATE_INVESTMENT_INSTITUTION"
    EMPLOYEE_STOCK_OWNERSHIP_PLAN = "EMPLOYEE_STOCK_OWNERSHIP_PLAN"
    EQUITY_INCENTIVE_ACCOUNT = "EQUITY_INCENTIVE_ACCOUNT"
    REPURCHASE_OR_OTHER_INTERNAL_ACCOUNT = "REPURCHASE_OR_OTHER_INTERNAL_ACCOUNT"
    CUSTODIAN = "CUSTODIAN"
    TRUSTEE = "TRUSTEE"
    NOMINEE = "NOMINEE"
    REGISTRATION_ACCOUNT = "REGISTRATION_ACCOUNT"
    UNKNOWN = "UNKNOWN"


class PartyRole(StrEnum):
    BENEFICIAL_OWNER = "BENEFICIAL_OWNER"
    SPONSOR = "SPONSOR"
    MANAGER = "MANAGER"
    CUSTODIAN = "CUSTODIAN"
    TRUSTEE = "TRUSTEE"
    NOMINEE = "NOMINEE"


class ClassificationConfidence(StrEnum):
    EXACT_REGISTRY = "EXACT_REGISTRY"
    EXACT_ALIAS = "EXACT_ALIAS"
    RULE_HIGH = "RULE_HIGH"
    RULE_MEDIUM = "RULE_MEDIUM"
    MANUAL_VERIFIED = "MANUAL_VERIFIED"
    UNCLASSIFIED = "UNCLASSIFIED"


@dataclass(frozen=True, slots=True)
class RollupFlags:
    is_external_institution: bool
    is_long_term_capital: bool
    is_active_secondary_market: bool
    is_employee_internal_capital: bool
    is_count_eligible: bool

    def as_dict(self) -> dict[str, bool]:
        return {
            "is_external_institution": self.is_external_institution,
            "is_long_term_capital": self.is_long_term_capital,
            "is_active_secondary_market": self.is_active_secondary_market,
            "is_employee_internal_capital": self.is_employee_internal_capital,
            "is_count_eligible": self.is_count_eligible,
        }


@dataclass(frozen=True, slots=True)
class TaxonomyEntry:
    top_class: InstitutionTopClass
    flags: RollupFlags


def _flags(
    external: bool,
    long_term: bool,
    active_secondary: bool,
    employee_internal: bool,
    count_eligible: bool,
) -> RollupFlags:
    return RollupFlags(external, long_term, active_secondary, employee_internal, count_eligible)


_PUBLIC_ACTIVE = TaxonomyEntry(InstitutionTopClass.PUBLIC_FUND, _flags(True, False, True, False, True))
_PUBLIC_PASSIVE = TaxonomyEntry(InstitutionTopClass.PUBLIC_FUND, _flags(True, False, False, False, True))
_SOCIAL_LONG = TaxonomyEntry(InstitutionTopClass.SOCIAL_PENSION, _flags(True, True, False, False, True))
_BANK_EXTERNAL = TaxonomyEntry(InstitutionTopClass.BANK_INSURANCE, _flags(True, False, False, False, True))
_INSURANCE_LONG = TaxonomyEntry(InstitutionTopClass.BANK_INSURANCE, _flags(True, True, False, False, True))
_PRIVATE_ACTIVE = TaxonomyEntry(InstitutionTopClass.PRIVATE_FUND, _flags(True, False, True, False, True))
_PRIVATE_OTHER = TaxonomyEntry(InstitutionTopClass.PRIVATE_FUND, _flags(True, False, False, False, True))
_PROFESSIONAL_ACTIVE = TaxonomyEntry(
    InstitutionTopClass.OTHER_PROFESSIONAL, _flags(True, False, True, False, True)
)
_PROFESSIONAL_OTHER = TaxonomyEntry(
    InstitutionTopClass.OTHER_PROFESSIONAL, _flags(True, False, False, False, True)
)
_SOVEREIGN_LONG = TaxonomyEntry(
    InstitutionTopClass.OTHER_PROFESSIONAL, _flags(True, True, False, False, True)
)
_EMPLOYEE = TaxonomyEntry(InstitutionTopClass.EMPLOYEE_INTERNAL, _flags(False, False, False, True, True))
_CHANNEL = TaxonomyEntry(InstitutionTopClass.NOMINEE_CHANNEL, _flags(False, False, False, False, False))
_UNKNOWN = TaxonomyEntry(InstitutionTopClass.UNCLASSIFIED, _flags(False, False, False, False, False))


TRUTH_TABLE: Mapping[InstitutionSubtype, TaxonomyEntry] = MappingProxyType(
    {
        InstitutionSubtype.ACTIVE_PUBLIC_FUND: _PUBLIC_ACTIVE,
        InstitutionSubtype.INDEX_ETF_PUBLIC_FUND: _PUBLIC_PASSIVE,
        InstitutionSubtype.OTHER_PUBLIC_FUND: _PUBLIC_PASSIVE,
        InstitutionSubtype.NATIONAL_SOCIAL_SECURITY_PORTFOLIO: _SOCIAL_LONG,
        InstitutionSubtype.BASIC_PENSION_PORTFOLIO: _SOCIAL_LONG,
        InstitutionSubtype.ENTERPRISE_ANNUITY: _SOCIAL_LONG,
        InstitutionSubtype.OCCUPATIONAL_ANNUITY: _SOCIAL_LONG,
        InstitutionSubtype.PENSION_PRODUCT: _SOCIAL_LONG,
        InstitutionSubtype.BANK_WEALTH_MANAGEMENT_PRODUCT: _BANK_EXTERNAL,
        InstitutionSubtype.BANK_PROPRIETARY_OR_STRATEGIC_ACCOUNT: _BANK_EXTERNAL,
        InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT: _INSURANCE_LONG,
        InstitutionSubtype.INSURANCE_AM_VERIFIED_INSURANCE_CAPITAL: _INSURANCE_LONG,
        InstitutionSubtype.INSURANCE_AM_THIRD_PARTY_OR_UNKNOWN_CAPITAL: _BANK_EXTERNAL,
        InstitutionSubtype.PRIVATE_SECURITIES_FUND: _PRIVATE_ACTIVE,
        InstitutionSubtype.PRIVATE_SECURITIES_FOF: _PRIVATE_OTHER,
        InstitutionSubtype.PRIVATE_EQUITY_FUND: _PRIVATE_OTHER,
        InstitutionSubtype.VENTURE_CAPITAL_FUND: _PRIVATE_OTHER,
        InstitutionSubtype.ACTIVE_BROKER_ASSET_MANAGEMENT_PLAN: _PROFESSIONAL_ACTIVE,
        InstitutionSubtype.BROKER_ASSET_MANAGEMENT_PLAN: _PROFESSIONAL_OTHER,
        InstitutionSubtype.ACTIVE_FUND_SEGREGATED_ACCOUNT: _PROFESSIONAL_ACTIVE,
        InstitutionSubtype.FUND_SEGREGATED_ACCOUNT: _PROFESSIONAL_OTHER,
        InstitutionSubtype.TRUST_PLAN: _PROFESSIONAL_OTHER,
        InstitutionSubtype.QFII_RQFII: _PROFESSIONAL_OTHER,
        InstitutionSubtype.SOVEREIGN_STATE_INVESTMENT_INSTITUTION: _SOVEREIGN_LONG,
        InstitutionSubtype.EMPLOYEE_STOCK_OWNERSHIP_PLAN: _EMPLOYEE,
        InstitutionSubtype.EQUITY_INCENTIVE_ACCOUNT: _EMPLOYEE,
        InstitutionSubtype.REPURCHASE_OR_OTHER_INTERNAL_ACCOUNT: _EMPLOYEE,
        InstitutionSubtype.CUSTODIAN: _CHANNEL,
        InstitutionSubtype.TRUSTEE: _CHANNEL,
        InstitutionSubtype.NOMINEE: _CHANNEL,
        InstitutionSubtype.REGISTRATION_ACCOUNT: _CHANNEL,
        InstitutionSubtype.UNKNOWN: _UNKNOWN,
    }
)

if set(TRUTH_TABLE) != set(InstitutionSubtype):
    raise RuntimeError("Institution V2.2 truth table does not cover every subtype")


def taxonomy_entry(subtype: InstitutionSubtype) -> TaxonomyEntry:
    """Return the immutable contract entry for a canonical subtype."""

    return TRUTH_TABLE[subtype]


@dataclass(frozen=True, slots=True)
class RoleAssignment:
    role: PartyRole
    party_name: str
    party_id: str | None = None

    def __post_init__(self) -> None:
        if not self.party_name.strip():
            raise ValueError("party_name must not be blank")


@dataclass(frozen=True, slots=True)
class VehicleIdentity:
    vehicle_id: str
    namespace: str
    canonical_components: tuple[tuple[str, str], ...]
    reuses_v21_product_id: bool = False

    def __post_init__(self) -> None:
        if not self.vehicle_id or not self.namespace:
            raise ValueError("vehicle identity fields must not be blank")


@dataclass(frozen=True, slots=True)
class ParsedHolderName:
    raw_name: str
    normalized_name: str
    vehicle_name: str
    segments: tuple[str, ...]
    explicit_roles: tuple[RoleAssignment, ...] = ()
    phase: str | None = None


@dataclass(frozen=True, slots=True)
class ReviewQueueEntry:
    raw_holder_name: str
    normalized_holder_name: str
    reason_codes: tuple[str, ...]
    fuzzy_candidates: tuple[str, ...] = ()
    provider_type: str | None = None


@dataclass(frozen=True, slots=True)
class RegistryMatch:
    registry_identifier: str
    canonical_name: str
    subtype: InstitutionSubtype
    vehicle_identity: VehicleIdentity
    roles: tuple[RoleAssignment, ...] = ()
    effective_from: date | None = None
    effective_to: date | None = None
    evidence_source: str = "official_registry"

    def __post_init__(self) -> None:
        if not self.registry_identifier.strip() or not self.canonical_name.strip():
            raise ValueError("registry match identifiers and canonical name must not be blank")
        if self.effective_from and self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("registry match effective_to must not precede effective_from")
        taxonomy_entry(self.subtype)


OfficialRegistryMatch = RegistryMatch


@dataclass(frozen=True, slots=True)
class ManualVerification:
    canonical_name: str
    subtype: InstitutionSubtype
    evidence_source: str
    vehicle_identity: VehicleIdentity | None = None
    roles: tuple[RoleAssignment, ...] = ()
    effective_from: date | None = None
    effective_to: date | None = None

    def __post_init__(self) -> None:
        if not self.canonical_name.strip() or not self.evidence_source.strip():
            raise ValueError("manual verification canonical name and evidence source must not be blank")
        if self.effective_from and self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("manual verification effective_to must not precede effective_from")
        if taxonomy_entry(self.subtype).flags.is_count_eligible and self.vehicle_identity is None:
            raise ValueError("count-eligible manual verification requires a canonical vehicle identity")


@dataclass(frozen=True, slots=True)
class IdentityContext:
    public_fund_product_id: str | None = None
    representative_share_code: str | None = None
    official_product_identifier: str | None = None
    approved_alias_vehicle_id: str | None = None
    legal_issuer: str | None = None
    account_identifier: str | None = None
    issuer_identifier: str | None = None
    phase: str | None = None
    effective_from: date | str | None = None
    effective_to: date | str | None = None
    verified_insurance_capital: bool = False
    verified_active_management: bool = False


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    raw_holder_name: str
    normalized_holder_name: str
    canonical_vehicle_name: str | None
    top_class: InstitutionTopClass
    subtype: InstitutionSubtype
    confidence: ClassificationConfidence
    rollup_flags: RollupFlags
    roles: tuple[RoleAssignment, ...]
    vehicle_identity: VehicleIdentity | None
    rule_id: str
    rule_version: str
    evidence_source: str
    effective_from: date | None = None
    effective_to: date | None = None
    manual_review_required: bool = False
    review_queue_entry: ReviewQueueEntry | None = None

    @property
    def vehicle_id(self) -> str | None:
        return self.vehicle_identity.vehicle_id if self.vehicle_identity else None

    @property
    def is_classified(self) -> bool:
        return self.subtype is not InstitutionSubtype.UNKNOWN

    @property
    def has_publishable_vehicle_identity(self) -> bool:
        return self.vehicle_identity is not None and self.rollup_flags.is_count_eligible

    def roles_for(self, role: PartyRole) -> tuple[RoleAssignment, ...]:
        return tuple(assignment for assignment in self.roles if assignment.role is role)


# Concise aliases for downstream package users.
InstitutionClass = InstitutionTopClass
TopLevelClass = InstitutionTopClass
Subtype = InstitutionSubtype
Role = PartyRole
Confidence = ClassificationConfidence
