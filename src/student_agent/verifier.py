"""Verifier agent: calls no tool, checks the draft finding against evidence and invariants.

A failed check never "fixes" the answer: the case is downgraded to ``insufficient_evidence`` /
``needs_investigation`` with a low confidence and no refund.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .agents import VERIFIER, CaseContext
from .rules import LOW_CONFIDENCE, MONEY_TOLERANCE, Finding, insufficient, money

ENTITY_FIELDS = ("order_ids", "item_ids", "seller_ids", "payment_references", "shipment_ids")
MAX_REFS = 20  # trace events accept at most 20 refs
DOWNGRADED_CONFIDENCE = 0.2


def _known_ids(ctx: CaseContext) -> set[str]:
    """Every entity id that appears in evidence received in this case."""
    ids: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                if key.endswith(("_id", "_reference")) and isinstance(inner, str):
                    ids.add(inner)
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    for evidence in ctx.evidence.values():
        walk(evidence["data"])
    return ids


def check(finding: Finding, ctx: CaseContext) -> str | None:
    """Return ``None`` when every invariant holds, otherwise a decision code for the trace."""
    if not 0 <= finding.confidence <= 1:
        return "CONFIDENCE_OUT_OF_RANGE"
    if any(key not in ctx.evidence for key in finding.cited_tools):
        return "CITED_EVIDENCE_NOT_RECEIVED"
    if any(line.amount_brl < 0 for line in finding.refund_lines):
        return "NEGATIVE_REFUND_LINE"
    refund = finding.refund_total
    if finding.case_status == "no_action" and refund > MONEY_TOLERANCE:
        return "NO_ACTION_WITH_REFUND"
    if refund > MONEY_TOLERANCE and finding.case_status != "action_required":
        return "REFUND_WITHOUT_ACTION_STATUS"
    if finding.case_status == "action_required" and not finding.actions:
        return "ACTION_REQUIRED_WITHOUT_ACTION"
    if finding.primary_issue == "insufficient_evidence" and (
            refund > 0 or finding.confidence > 0.5):
        return "INSUFFICIENT_EVIDENCE_TOO_CONFIDENT"
    known = _known_ids(ctx)
    if finding.primary_issue != "insufficient_evidence":
        for name in ENTITY_FIELDS:
            if any(entity not in known for entity in finding.entities.get(name, ())):
                return f"UNKNOWN_ENTITY_{name.upper()}"
        if any(line.entity_id and line.entity_id not in known for line in finding.refund_lines):
            return "REFUND_LINE_ENTITY_UNKNOWN"
    sellers = set(finding.entities.get("seller_ids", ()))
    if any(kind == "seller" and party not in sellers for kind, party in finding.parties):
        return "SELLER_PARTY_NOT_IN_ENTITIES"
    return None


def verify(finding: Finding, ctx: CaseContext, order_id: str | None) -> Finding:
    problem = check(finding, ctx)
    if problem is not None:
        cited = tuple(key for key in finding.cited_tools if key in ctx.evidence) or tuple(
            ctx.evidence)
        downgraded = insufficient(problem, cited, (order_id,) if order_id else ())
        finding = replace(downgraded, confidence=min(LOW_CONFIDENCE, DOWNGRADED_CONFIDENCE))
    refs = [r for r in (ctx.ref(k) for k in finding.cited_tools) if r][:MAX_REFS]
    ctx.emit("verification_completed", VERIFIER, target="coordinator",
             decision_code="PASS" if problem is None else f"DOWNGRADED_{problem}"[:80],
             evidence_refs=refs or None,
             attributes={"primary_issue": finding.primary_issue,
                         "refund_brl": finding.refund_total})
    return finding


def to_output(finding: Finding, ctx: CaseContext) -> dict[str, Any]:
    refs = list(dict.fromkeys(r for r in (ctx.ref(k) for k in finding.cited_tools) if r))
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": ctx.case_id,
        "assessment": {"primary_issue": finding.primary_issue,
                       "case_status": finding.case_status,
                       "confidence": finding.confidence},
        "affected_entities": {name: list(dict.fromkeys(finding.entities.get(name, ())))
                              for name in ENTITY_FIELDS},
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": code, "rank": rank}
                              for rank, code in enumerate(finding.cause_codes[:5], 1)],
            "responsible_parties": [{"party_type": kind, "party_id": party}
                                    for kind, party in finding.parties[:5]],
        },
        "evidence_refs": refs[:30],
        "data_conflicts": list(finding.conflicts[:5]),
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": money(finding.refund_total),
            "refund_lines": [{"reason_code": line.reason_code, "amount_brl": line.amount_brl,
                              "entity_id": line.entity_id} for line in finding.refund_lines],
        },
        "resolution_actions": list(dict.fromkeys(finding.actions)),
    }
