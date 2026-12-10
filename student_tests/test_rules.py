"""Unit tests for the student's rules, verifier and coordinator (offline, synthetic data).

Run: ``pytest student_tests -q`` (the course's ``tests/`` folder is left untouched).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from student_agent.claims import ClaimType, read_claim
from student_agent.contracts import Contracts
from student_agent.resilience import ResilientGateway
from student_agent.rules import delivery_facts, payment_facts, payment_finding, refund_facts
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

ROOT = Path(__file__).resolve().parents[1]
ORDER = "o" * 32


@pytest.mark.parametrize(("message", "expected"), [
    ("Where is the refund for canceled order X?", ClaimType.REFUND_STATUS),
    ("My order X was canceled but I was still charged R$ 56.47.", ClaimType.CANCELED_CHARGED),
    ("Order X: item out of stock and I was charged anyway.", ClaimType.UNAVAILABLE_CHARGED),
    ("I never received order X. Refund me now.", ClaimType.NOT_RECEIVED),
    ("Order X arrived 9 days late.", ClaimType.LATE_DELIVERY),
    ("I see the same charge twice for order X.", ClaimType.DUPLICATE_CHARGE),
    ("I was charged more than the price of order X.", ClaimType.OVERCHARGE),
    ("Something is wrong with the payment of my order X.", ClaimType.PAYMENT_GENERIC),
    ("Hello?", ClaimType.UNKNOWN),
])
def test_read_claim_routes_message(message: str, expected: ClaimType) -> None:
    assert read_claim(message).claim_type is expected


def test_read_claim_extracts_claimed_numbers_without_trusting_them() -> None:
    claim = read_claim("Order X arrived 22 days late, I paid R$ 61.19")
    assert claim.claimed_days_late == 22
    assert claim.claimed_amount_brl == 61.19


def _pay(ref: str, auth: str, seq: int, value: float) -> dict[str, Any]:
    return {"payment_reference": ref, "authorization_id": auth, "payment_sequential": seq,
            "payment_value": value, "status": "captured"}


ITEMS = [{"item_id": "i1", "price": 100.0, "freight_value": 20.0, "seller_id": "s1",
          "shipping_limit_date": "2018-01-05 10:00:00"}]


def test_duplicate_capture_refunds_the_later_capture() -> None:
    facts = payment_facts([_pay("p1", "a1", 1, 120.0), _pay("p2", "a1", 2, 120.0)], ITEMS)
    finding = payment_finding(facts, ORDER, {})
    assert finding.primary_issue == "duplicate_charge"
    assert [(line.entity_id, line.amount_brl) for line in finding.refund_lines] == [("p2", 120.0)]


def test_split_payment_summing_to_total_is_valid() -> None:
    facts = payment_facts([_pay("p1", "a1", 1, 70.0), _pay("p2", "a2", 2, 50.0)], ITEMS)
    finding = payment_finding(facts, ORDER, {})
    assert (finding.primary_issue, finding.case_status, finding.refund_total) == (
        "valid_split_payment", "no_action", 0.0)


def test_overcharge_refunds_the_difference() -> None:
    finding = payment_finding(payment_facts([_pay("p1", "a1", 1, 131.5)], ITEMS), ORDER, {})
    assert (finding.primary_issue, finding.refund_total) == ("payment_mismatch", 11.5)


def test_single_matching_capture_contradicts_the_claim() -> None:
    finding = payment_finding(payment_facts([_pay("p1", "a1", 1, 120.0)], ITEMS), ORDER, {})
    assert finding.primary_issue == "unsupported_claim"


def _order(delivered: str) -> dict[str, Any]:
    return {"order_status": "delivered", "order_estimated_delivery_date": "2018-01-10 00:00:00",
            "order_delivered_customer_date": delivered,
            "order_delivered_carrier_date": "2018-01-04 09:00:00"}


def _shipment(delivered: str, handed: str = "2018-01-04 09:00:00") -> dict[str, Any]:
    return {"shipment_id": "sh1", "carrier_id": "c1", "status": "delivered",
            "delivered_at": delivered, "handed_to_carrier_at": handed}


def test_lateness_uses_calendar_days_and_carrier_tracking() -> None:
    facts = delivery_facts(_order("2018-01-10 08:00:00"), _shipment("2018-01-11 01:00:00"),
                           ITEMS)
    assert facts.days_late == 1
    assert [c["field"] for c in facts.conflicts] == ["delivery_date"]
    assert facts.seller_late_handoff is False


def test_handoff_after_shipping_limit_blames_the_seller() -> None:
    facts = delivery_facts(_order("2018-01-12 08:00:00"),
                           _shipment("2018-01-12 08:00:00", handed="2018-01-05 11:00:00"), ITEMS)
    assert facts.seller_late_handoff is True
    # The order record says 01-04 but carrier tracking says 01-05: tracking wins, conflict kept.
    assert [c["field"] for c in facts.conflicts] == ["handed_to_carrier_date"]


def test_refund_within_sla_is_pending() -> None:
    refund = [{"refund_id": "r1", "status": "pending", "amount": 10, "payment_reference": "p1",
               "requested_at": "2018-01-01 00:00:00", "expected_by": "2018-01-16 00:00:00"}]
    assert refund_facts(refund, "2018-01-10T00:00:00Z", 15).within_sla is True
    assert refund_facts(refund, "2018-01-20T00:00:00Z", 15).within_sla is False


# --- coordinator end to end, against an in-memory evidence source -----------------------

POLICIES = {
    "refund": {"canceled_or_unavailable_after_payment": "Refund all.", "refund_line_entity": "x"},
    "late_delivery": {"definition": "d", "compensation": "c", "responsibility": "r"},
    "refund_sla": {"processing_days": 15, "pending_within_sla": "p", "failed_refund": "f"},
    "payments": {"split_payment": "s", "duplicate_capture": "d", "overcharge": "o"},
    "data_sources": {"delivery_date": "shipment"},
}


class FakeSource:
    def __init__(self, orders: dict[str, dict[str, Any]]) -> None:
        self.orders = orders
        self.counter = 0

    async def list_tools(self) -> list[str]:
        return ["get_order", "get_payments", "get_refunds", "get_policy"]

    async def call(self, tool_name: str, *, case_id: str, **args: str) -> dict[str, Any]:
        self.counter += 1
        order = self.orders.get(args.get("order_id", ""))
        domain, data = {
            "get_order": ("order", order or {"order_id": args.get("order_id"), "found": False}),
            "get_payments": ("payment", {"found": True, "payments": (order or {}).get("pay", [])}),
            "get_refunds": ("refund", {"found": True, "refunds": []}),
            "get_policy": ("policy", {"topic": args.get("topic"),
                                      **POLICIES.get(args.get("topic", ""), {})}),
        }[tool_name]
        return {"schema_version": "day26-mcp-evidence-v1", "domain": domain, "data": data,
                "evidence_ref": f"ev_TEST_{self.counter:024d}", "result_hash": "sha256:x"}


def _solve(case: dict[str, Any], source: FakeSource, tmp_path: Path) -> dict[str, Any]:
    contracts = Contracts(ROOT / "contracts" / "schemas")
    trace = TraceWriter(tmp_path / "trace.jsonl", contracts)
    output = asyncio.run(solve_case(case, ResilientGateway(source), trace))
    contracts.validate_output(output, "test output")
    return output


def test_missing_order_is_insufficient_evidence_citing_the_absence(tmp_path: Path) -> None:
    case = {"case_id": "T_001", "received_at": "2018-01-01T00:00:00Z",
            "referenced_order_ids": [ORDER], "customer_message": "I paid and never heard back"}
    output = _solve(case, FakeSource({}), tmp_path)
    assert output["assessment"]["primary_issue"] == "insufficient_evidence"
    assert output["assessment"]["confidence"] <= 0.5
    assert len(output["evidence_refs"]) == 1


def test_canceled_paid_order_refunds_captured_amount(tmp_path: Path) -> None:
    orders = {ORDER: {"order_id": ORDER, "order_status": "canceled",
                      "pay": [_pay("p1", "a1", 1, 56.47)]}}
    case = {"case_id": "T_002", "received_at": "2018-01-01T00:00:00Z",
            "referenced_order_ids": [ORDER],
            "customer_message": "My order was canceled but I was still charged R$ 99.00"}
    output = _solve(case, FakeSource(orders), tmp_path)
    assert output["assessment"]["primary_issue"] == "canceled_order_paid"
    assert output["financial_resolution"]["recommended_refund_brl"] == 56.47  # not the claim
    events = (tmp_path / "trace.jsonl").read_text(encoding="utf-8")
    assert '"decision_code":"PASS"' in events
