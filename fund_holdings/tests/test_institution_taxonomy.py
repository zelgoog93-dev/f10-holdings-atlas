from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from fund_holdings.institutions import (
    DEFAULT_ALIAS_SEED_PATH,
    TRUTH_TABLE,
    AliasRecord,
    AliasRegistry,
    AliasRegistryError,
    ClassificationConfidence,
    IdentityContext,
    IdentityResolutionError,
    InstitutionSubtype,
    InstitutionTopClass,
    ManualVerification,
    PartyRole,
    RegistryMatch,
    RoleAssignment,
    build_bank_insurance_identity,
    build_employee_plan_identity,
    build_private_fund_identity,
    build_public_fund_identity,
    build_social_pension_identity,
    classify_holder_name,
    collect_review_queue,
    load_alias_registry,
    normalize_holder_name,
    parse_holder_name,
)


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "institutions" / "taxonomy_cases.json"
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
FLAG_FIELDS = (
    "is_external_institution",
    "is_long_term_capital",
    "is_active_secondary_market",
    "is_employee_internal_capital",
    "is_count_eligible",
)


@pytest.mark.parametrize(
    "case",
    FIXTURE["classification_cases"],
    ids=[case["id"] for case in FIXTURE["classification_cases"]],
)
def test_golden_holder_classification_cases(case: dict[str, object]) -> None:
    context_values = case.get("identity_context", {})
    assert isinstance(context_values, dict)
    result = classify_holder_name(
        str(case["raw_name"]),
        as_of=str(case["as_of"]),
        identity_context=IdentityContext(**context_values),
    )

    assert result.raw_holder_name == case["raw_name"]
    assert result.top_class is InstitutionTopClass(case["top_class"])
    assert result.subtype is InstitutionSubtype(case["subtype"])
    assert result.confidence is ClassificationConfidence(case["confidence"])
    assert tuple(getattr(result.rollup_flags, field) for field in FLAG_FIELDS) == tuple(case["flags"])
    assert result.manual_review_required is case["manual_review_required"]

    expected_vehicle_id = case["vehicle_id"]
    if expected_vehicle_id == "NONEMPTY":
        assert result.vehicle_id
    else:
        assert result.vehicle_id == expected_vehicle_id

    required_roles = case["required_roles"]
    assert isinstance(required_roles, dict)
    for role_value, expected_parties in required_roles.items():
        actual = {assignment.party_name for assignment in result.roles_for(PartyRole(role_value))}
        assert set(expected_parties).issubset(actual)


def test_truth_table_covers_every_subtype_with_exact_contract_flags() -> None:
    expected = FIXTURE["truth_table"]
    assert set(expected) == {subtype.value for subtype in InstitutionSubtype}
    assert set(TRUTH_TABLE) == set(InstitutionSubtype)

    for subtype_name, expected_flags in expected.items():
        actual = TRUTH_TABLE[InstitutionSubtype(subtype_name)].flags
        assert tuple(getattr(actual, field) for field in FLAG_FIELDS) == tuple(expected_flags)


def test_truth_table_top_classes_are_not_inferred_from_rollup_flags() -> None:
    assert TRUTH_TABLE[InstitutionSubtype.EMPLOYEE_STOCK_OWNERSHIP_PLAN].top_class is InstitutionTopClass.EMPLOYEE_INTERNAL
    assert TRUTH_TABLE[InstitutionSubtype.CUSTODIAN].top_class is InstitutionTopClass.NOMINEE_CHANNEL
    assert TRUTH_TABLE[InstitutionSubtype.UNKNOWN].top_class is InstitutionTopClass.UNCLASSIFIED
    assert TRUTH_TABLE[InstitutionSubtype.BANK_PROPRIETARY_OR_STRATEGIC_ACCOUNT].top_class is InstitutionTopClass.BANK_INSURANCE


def test_parser_preserves_raw_name_and_normalizes_only_presentation_noise() -> None:
    raw = "  中国工商银行股份有限公司 － 华夏沪深300ETF（托管人：中国工商银行股份有限公司）  "
    parsed = parse_holder_name(raw)

    assert parsed.raw_name == raw
    assert parsed.normalized_name == "中国工商银行股份有限公司-华夏沪深300etf(托管人:中国工商银行股份有限公司)"
    assert parsed.vehicle_name == "华夏沪深300etf"
    assert len(parsed.explicit_roles) == 1
    assert parsed.explicit_roles[0].role is PartyRole.CUSTODIAN


def test_exact_alias_is_inclusive_and_requires_an_effective_date() -> None:
    identity = build_private_fund_identity(
        InstitutionSubtype.PRIVATE_SECURITIES_FUND,
        official_product_identifier="AMAC-EXACT-001",
    )
    aliases = AliasRegistry(
        [
            AliasRecord(
                alias="星辰一号",
                canonical_name="上海星辰私募证券投资基金一号",
                subtype=InstitutionSubtype.PRIVATE_SECURITIES_FUND,
                vehicle_identity=identity,
                effective_from=date(2024, 1, 1),
                effective_to=date(2024, 12, 31),
                evidence_source="approved_test_alias",
            )
        ]
    )

    at_start = classify_holder_name("星辰一号", as_of="2024-01-01", alias_registry=aliases)
    at_end = classify_holder_name("星辰一号", as_of="2024-12-31", alias_registry=aliases)
    missing_date = classify_holder_name("星辰一号", alias_registry=aliases)
    expired = classify_holder_name("星辰一号", as_of="2025-01-01", alias_registry=aliases)

    assert at_start.confidence is ClassificationConfidence.EXACT_ALIAS
    assert at_end.vehicle_id == identity.vehicle_id
    assert missing_date.subtype is InstitutionSubtype.UNKNOWN
    assert "ALIAS_AS_OF_REQUIRED" in missing_date.review_queue_entry.reason_codes
    assert expired.subtype is InstitutionSubtype.UNKNOWN
    assert "ALIAS_OUTSIDE_EFFECTIVE_RANGE" in expired.review_queue_entry.reason_codes


def test_alias_registry_rejects_overlapping_exact_alias_intervals() -> None:
    first = AliasRecord(
        alias="同一别名",
        canonical_name="主体甲",
        subtype=InstitutionSubtype.NOMINEE,
        effective_from=date(2024, 1, 1),
        effective_to=date(2024, 6, 30),
    )
    second = AliasRecord(
        alias="同一别名",
        canonical_name="主体乙",
        subtype=InstitutionSubtype.NOMINEE,
        effective_from=date(2024, 6, 30),
        effective_to=date(2024, 12, 31),
    )

    with pytest.raises(AliasRegistryError, match="overlapping effective intervals"):
        AliasRegistry([first, second])


def test_default_alias_seed_is_schema_valid_and_release_bounded() -> None:
    registry = load_alias_registry(DEFAULT_ALIAS_SEED_PATH)
    assert len(registry.records) == 3
    assert all(record.effective_from == date(2022, 12, 31) for record in registry.records)
    assert all(record.effective_to == date(2026, 3, 31) for record in registry.records)


def test_exact_registry_precedes_an_exact_alias() -> None:
    aliases = AliasRegistry(
        [
            AliasRecord(
                alias="冲突名称",
                canonical_name="名义持有人",
                subtype=InstitutionSubtype.NOMINEE,
            )
        ]
    )
    registry_identity = build_public_fund_identity("V21-REGISTRY-WINS")
    registry_match = RegistryMatch(
        registry_identifier="OFFICIAL-001",
        canonical_name="规范主动公募基金",
        subtype=InstitutionSubtype.ACTIVE_PUBLIC_FUND,
        vehicle_identity=registry_identity,
    )

    result = classify_holder_name(
        "冲突名称",
        alias_registry=aliases,
        registry_match=registry_match,
    )

    assert result.confidence is ClassificationConfidence.EXACT_REGISTRY
    assert result.subtype is InstitutionSubtype.ACTIVE_PUBLIC_FUND
    assert result.vehicle_id == "V21-REGISTRY-WINS"


def test_fuzzy_and_provider_matches_only_create_unclassified_review_entries() -> None:
    result = classify_holder_name(
        "星晨投资顾问中心",
        provider_type="私募基金",
        fuzzy_candidates=["星辰私募证券投资基金", "星辰私募证券投资基金"],
    )

    assert result.top_class is InstitutionTopClass.UNCLASSIFIED
    assert result.subtype is InstitutionSubtype.UNKNOWN
    assert result.confidence is ClassificationConfidence.UNCLASSIFIED
    assert result.vehicle_id is None
    assert result.rollup_flags.is_count_eligible is False
    assert result.review_queue_entry is not None
    assert result.review_queue_entry.fuzzy_candidates == ("星辰私募证券投资基金",)
    assert "FUZZY_MATCH_REVIEW_ONLY" in result.review_queue_entry.reason_codes
    assert "PROVIDER_TYPE_SUPPORT_ONLY" in result.review_queue_entry.reason_codes


def test_manager_or_custodian_text_cannot_reclassify_the_beneficial_vehicle() -> None:
    insurance_manager = classify_holder_name(
        "未知稳健产品（管理人：太平保险资产管理有限公司）"
    )
    nominee_custodian = classify_holder_name(
        "未知稳健产品（托管人：香港中央结算有限公司）"
    )

    assert insurance_manager.subtype is InstitutionSubtype.UNKNOWN
    assert insurance_manager.roles_for(PartyRole.MANAGER) == (
        RoleAssignment(PartyRole.MANAGER, "太平保险资产管理有限公司"),
    )
    assert nominee_custodian.subtype is InstitutionSubtype.UNKNOWN
    assert nominee_custodian.roles_for(PartyRole.CUSTODIAN) == (
        RoleAssignment(PartyRole.CUSTODIAN, "香港中央结算有限公司"),
    )


def test_manual_verification_can_resolve_only_after_deterministic_sources_miss() -> None:
    identity = build_bank_insurance_identity(
        InstitutionSubtype.BANK_WEALTH_MANAGEMENT_PRODUCT,
        "示例银行股份有限公司",
        "理财产品登记编码 C101",
    )
    manual = ManualVerification(
        canonical_name="示例银行稳健一号理财产品",
        subtype=InstitutionSubtype.BANK_WEALTH_MANAGEMENT_PRODUCT,
        vehicle_identity=identity,
        evidence_source="manual_ticket_001",
    )
    result = classify_holder_name("内部简称C101", provider_type="银行", manual_verification=manual)

    assert result.confidence is ClassificationConfidence.MANUAL_VERIFIED
    assert result.vehicle_id == identity.vehicle_id


def test_public_product_identity_reuses_exact_v21_id() -> None:
    identity = build_public_fund_identity("V21-PRODUCT-0099", "510300.SH")

    assert identity.vehicle_id == "V21-PRODUCT-0099"
    assert identity.reuses_v21_product_id is True
    with pytest.raises(IdentityResolutionError, match="supplied exactly"):
        build_public_fund_identity(" V21-PRODUCT-0099 ")


def test_social_and_basic_pension_namespaces_never_collide() -> None:
    social = build_social_pension_identity(
        InstitutionSubtype.NATIONAL_SOCIAL_SECURITY_PORTFOLIO,
        "一一四组合",
    )
    basic = build_social_pension_identity(
        InstitutionSubtype.BASIC_PENSION_PORTFOLIO,
        "一一四组合",
    )

    assert social.vehicle_id != basic.vehicle_id
    assert social.vehicle_id == build_social_pension_identity(
        InstitutionSubtype.NATIONAL_SOCIAL_SECURITY_PORTFOLIO,
        "一一四组合",
    ).vehicle_id
    classified_social = classify_holder_name("全国社保基金一一四组合")
    assert classified_social.vehicle_id == social.vehicle_id


def test_bank_insurance_identity_requires_issuer_and_complete_account() -> None:
    base = build_bank_insurance_identity(
        InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT,
        "甲保险股份有限公司",
        "传统账户-001",
    )
    different_issuer = build_bank_insurance_identity(
        InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT,
        "乙保险股份有限公司",
        "传统账户-001",
    )
    different_account = build_bank_insurance_identity(
        InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT,
        "甲保险股份有限公司",
        "传统账户-002",
    )
    delimiter_variant = build_bank_insurance_identity(
        InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT,
        "甲保险股份有限公司-传统账户",
        "001",
    )

    assert len({base.vehicle_id, different_issuer.vehicle_id, different_account.vehicle_id, delimiter_variant.vehicle_id}) == 4
    with pytest.raises(IdentityResolutionError, match="legal_issuer_or_owner"):
        build_bank_insurance_identity(
            InstitutionSubtype.INSURANCE_OWN_FUNDS_ACCOUNT,
            "",
            "传统账户-001",
        )


def test_private_fund_identity_never_comes_from_an_unverified_name() -> None:
    with pytest.raises(IdentityResolutionError, match="official product identifier"):
        build_private_fund_identity(InstitutionSubtype.PRIVATE_SECURITIES_FUND)

    securities = build_private_fund_identity(
        InstitutionSubtype.PRIVATE_SECURITIES_FUND,
        official_product_identifier="AMAC-S-001",
    )
    private_equity = build_private_fund_identity(
        InstitutionSubtype.PRIVATE_EQUITY_FUND,
        official_product_identifier="AMAC-S-001",
    )
    approved_alias = build_private_fund_identity(
        InstitutionSubtype.PRIVATE_SECURITIES_FUND,
        approved_alias_vehicle_id=securities.vehicle_id,
    )

    assert securities.vehicle_id == private_equity.vehicle_id
    assert approved_alias.vehicle_id == securities.vehicle_id


def test_employee_plan_identity_includes_issuer_phase_and_effective_interval() -> None:
    kwargs = {
        "subtype": InstitutionSubtype.EMPLOYEE_STOCK_OWNERSHIP_PLAN,
        "normalized_plan_name": "示例公司员工持股计划",
        "effective_from": "2025-01-01",
        "effective_to": "2026-12-31",
    }
    phase_one = build_employee_plan_identity(
        issuer_identifier="688001.SH",
        phase_or_tranche="第一期",
        **kwargs,
    )
    phase_two = build_employee_plan_identity(
        issuer_identifier="688001.SH",
        phase_or_tranche="第二期",
        **kwargs,
    )
    other_issuer = build_employee_plan_identity(
        issuer_identifier="688002.SH",
        phase_or_tranche="第一期",
        **kwargs,
    )
    other_interval = build_employee_plan_identity(
        issuer_identifier="688001.SH",
        phase_or_tranche="第一期",
        **{**kwargs, "effective_from": "2025-02-01"},
    )

    assert len({phase_one.vehicle_id, phase_two.vehicle_id, other_issuer.vehicle_id, other_interval.vehicle_id}) == 4
    with pytest.raises(IdentityResolutionError, match="phase_or_tranche"):
        build_employee_plan_identity(
            issuer_identifier="688001.SH",
            phase_or_tranche="",
            **kwargs,
        )


@pytest.mark.parametrize(
    ("raw_name", "context", "expected_subtype"),
    [
        ("示例企业年金计划", IdentityContext(), InstitutionSubtype.ENTERPRISE_ANNUITY),
        ("示例职业年金计划", IdentityContext(), InstitutionSubtype.OCCUPATIONAL_ANNUITY),
        ("示例私募证券投资基金FOF", IdentityContext(), InstitutionSubtype.PRIVATE_SECURITIES_FOF),
        ("示例创业投资基金", IdentityContext(), InstitutionSubtype.VENTURE_CAPITAL_FUND),
        (
            "示例证券主动权益集合资产管理计划",
            IdentityContext(verified_active_management=True),
            InstitutionSubtype.ACTIVE_BROKER_ASSET_MANAGEMENT_PLAN,
        ),
        ("示例资金信托计划", IdentityContext(), InstitutionSubtype.TRUST_PLAN),
        ("示例机构RQFII账户", IdentityContext(), InstitutionSubtype.QFII_RQFII),
        ("示例国家投资公司", IdentityContext(), InstitutionSubtype.SOVEREIGN_STATE_INVESTMENT_INSTITUTION),
    ],
)
def test_required_structural_subtypes_are_deterministic(
    raw_name: str,
    context: IdentityContext,
    expected_subtype: InstitutionSubtype,
) -> None:
    assert classify_holder_name(raw_name, identity_context=context).subtype is expected_subtype


def test_verified_insurance_capital_changes_only_the_insurance_am_truth_row() -> None:
    raw_name = "太平资产管理有限公司-稳健保险资产管理产品"
    common = {
        "legal_issuer": "太平资产管理有限公司",
        "account_identifier": "稳健保险资产管理产品",
    }
    unknown = classify_holder_name(raw_name, identity_context=IdentityContext(**common))
    verified = classify_holder_name(
        raw_name,
        identity_context=IdentityContext(**common, verified_insurance_capital=True),
    )

    assert unknown.subtype is InstitutionSubtype.INSURANCE_AM_THIRD_PARTY_OR_UNKNOWN_CAPITAL
    assert unknown.rollup_flags.is_long_term_capital is False
    assert verified.subtype is InstitutionSubtype.INSURANCE_AM_VERIFIED_INSURANCE_CAPITAL
    assert verified.rollup_flags.is_long_term_capital is True


def test_review_queue_collects_unknown_and_unverified_private_identity() -> None:
    results = [
        classify_holder_name("完全未知主体"),
        classify_holder_name("示例私募证券投资基金"),
        classify_holder_name(
            "中国工商银行-示例指数证券投资基金",
            identity_context=IdentityContext(public_fund_product_id="V21-COUNTABLE"),
        ),
    ]

    queue = collect_review_queue(results)
    assert len(queue) == 2
    assert {reason for entry in queue for reason in entry.reason_codes} >= {
        "NO_DETERMINISTIC_MATCH",
        "PRIVATE_FUND_REGISTRY_ID_REQUIRED",
    }


def test_normalization_is_exact_not_fuzzy() -> None:
    assert normalize_holder_name("  Alpha  基金－产品Ａ  ") == "alpha 基金-产品a"
    assert normalize_holder_name("星辰") != normalize_holder_name("星晨")
