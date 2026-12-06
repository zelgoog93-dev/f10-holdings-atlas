"""Conservative holder-name normalization and role-aware parsing."""

from __future__ import annotations

import re

from ..holder_names import normalize_holder_name
from .models import ParsedHolderName, PartyRole, RoleAssignment

__all__ = ["normalize_holder_name", "parse_holder_name"]
_ROLE_CLAUSE_RE = re.compile(
    r"[\(\[]\s*(?P<label>共同管理人|共同管理|管理人|托管人|受托人|名义持有人|资金所有人|发起人)"
    r"\s*:\s*(?P<parties>[^\)\]]+?)\s*[\)\]]"
)
_ROLE_LABELS = {
    "共同管理人": PartyRole.MANAGER,
    "共同管理": PartyRole.MANAGER,
    "管理人": PartyRole.MANAGER,
    "托管人": PartyRole.CUSTODIAN,
    "受托人": PartyRole.TRUSTEE,
    "名义持有人": PartyRole.NOMINEE,
    "资金所有人": PartyRole.BENEFICIAL_OWNER,
    "发起人": PartyRole.SPONSOR,
}
_PUBLIC_FUND_MARKER_RE = re.compile(
    r"(?:交易型开放式指数|指数(?:型|增强)?|ETF|LOF|股票型|混合型|公募|证券投资基金)",
    re.IGNORECASE,
)
_EMPLOYEE_MARKER_RE = re.compile(r"(?:员工持股计划|股权激励|回购(?:专用|专户|账户))")
_ANNUITY_MARKER_RE = re.compile(r"(?:企业年金|职业年金|养老金产品)")
_PHASE_RE = re.compile(r"第[0-9一二三四五六七八九十百千万零〇两]+(?:期|批|次|号)|[0-9一二三四五六七八九十]+号")


def _split_parties(value: str) -> tuple[str, ...]:
    parties = []
    for candidate in re.split(r"[、,;]+", value):
        name = normalize_holder_name(candidate)
        if name and name not in parties:
            parties.append(name)
    return tuple(parties)


def _dedupe_roles(assignments: list[RoleAssignment]) -> tuple[RoleAssignment, ...]:
    deduped: list[RoleAssignment] = []
    seen: set[tuple[PartyRole, str, str | None]] = set()
    for assignment in assignments:
        key = (assignment.role, assignment.party_name, assignment.party_id)
        if key not in seen:
            seen.add(key)
            deduped.append(assignment)
    return tuple(deduped)


def parse_holder_name(raw_name: str | None) -> ParsedHolderName:
    """Parse exact syntactic roles while retaining the unmodified source name."""

    raw = raw_name or ""
    normalized = normalize_holder_name(raw)
    assignments: list[RoleAssignment] = []

    for match in _ROLE_CLAUSE_RE.finditer(normalized):
        role = _ROLE_LABELS[match.group("label")]
        assignments.extend(
            RoleAssignment(role=role, party_name=party)
            for party in _split_parties(match.group("parties"))
        )

    without_role_clauses = _ROLE_CLAUSE_RE.sub("", normalized).strip(" -")
    segments = tuple(part for part in without_role_clauses.split("-") if part)
    vehicle_name = without_role_clauses

    if len(segments) > 1:
        lead = segments[0]
        remainder = "-".join(segments[1:])
        if "银行" in lead and _PUBLIC_FUND_MARKER_RE.search(remainder):
            assignments.append(RoleAssignment(PartyRole.CUSTODIAN, lead))
            vehicle_name = remainder
        elif "信托" in lead and (_EMPLOYEE_MARKER_RE.search(remainder) or _ANNUITY_MARKER_RE.search(remainder)):
            assignments.append(RoleAssignment(PartyRole.TRUSTEE, lead))
            vehicle_name = remainder
        elif (
            re.search(r"(?:证券|基金管理|资产管理|投资管理)(?:股份)?有限公司|证券公司", lead)
            and (_EMPLOYEE_MARKER_RE.search(remainder) or _ANNUITY_MARKER_RE.search(remainder))
        ):
            assignments.extend(
                RoleAssignment(PartyRole.MANAGER, party) for party in _split_parties(lead)
            )
            vehicle_name = remainder
        elif re.search(r"(?:基金管理|资产管理)(?:股份)?有限公司", lead):
            assignments.extend(
                RoleAssignment(PartyRole.MANAGER, party) for party in _split_parties(lead)
            )
            vehicle_name = remainder

    phase_match = _PHASE_RE.search(vehicle_name)
    return ParsedHolderName(
        raw_name=raw,
        normalized_name=normalized,
        vehicle_name=vehicle_name,
        segments=segments,
        explicit_roles=_dedupe_roles(assignments),
        phase=phase_match.group(0) if phase_match else None,
    )
