"""Pure business rules: evidence data in, facts and findings out. No I/O, no MCP calls.

Every function here works only on ``data`` returned by the MCP Evidence Gateway, so the same
rules can be unit-tested offline (``student_tests/``).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

MONEY_TOLERANCE = 0.01  # BRL, two-decimal amounts
CONFIDENT = 0.9
CONFIDENT_WITH_CONFLICT = 0.85
CONTRADICTED_CLAIM = 0.85
LOW_CONFIDENCE = 0.3


def money(value: float) -> float:
    return round(value + 0.0, 2)


def parse_ts(value: str | None) -> datetime | None:
    """Accept both ``2018-04-06 11:45:09`` (sources) and ``2018-04-06T11:45:09Z`` (inputs)."""
    if not value:
        return None
    text = value.strip().replace("T", " ").removesuffix("Z")
    return datetime.fromisoformat(text)


# --- facts computed by specialist agents -------------------------------------------------


@dataclass(frozen=True)
class Capture:
    payment_reference: str
    authorization_id: str | None
    sequential: int
    value: float


@dataclass(frozen=True)
class PaymentFacts:
    captures: tuple[Capture, ...]
    captured_total: float
    expected_total: float  # items price + freight
    duplicates: tuple[Capture, ...]  # captures repeating an earlier (authorization, amount)
    overcharge: float  # captured above expected, after removing duplicates


def items_total(items: list[dict[str, Any]]) -> float:
    return money(sum(float(i["price"]) + float(i["freight_value"]) for i in items))


def freight_total(items: list[dict[str, Any]]) -> float:
    return money(sum(float(i["freight_value"]) for i in items))


def payment_facts(payments: list[dict[str, Any]], items: list[dict[str, Any]]) -> PaymentFacts:
    captures = tuple(
        Capture(p["payment_reference"], p.get("authorization_id"),
                int(p.get("payment_sequential") or 0), float(p["payment_value"]))
        for p in payments if p.get("status", "captured") == "captured"
    )
    groups: dict[tuple[str | None, float], list[Capture]] = defaultdict(list)
    for capture in sorted(captures, key=lambda c: c.sequential):
        if capture.authorization_id:
            groups[(capture.authorization_id, money(capture.value))].append(capture)
    duplicates = tuple(c for group in groups.values() for c in group[1:])
    captured = money(sum(c.value for c in captures))
    expected = items_total(items)
    kept = money(captured - sum(c.value for c in duplicates))
    over = money(kept - expected) if items and kept - expected > MONEY_TOLERANCE else 0.0
    return PaymentFacts(captures, captured, expected, duplicates, over)


@dataclass(frozen=True)
class DeliveryFacts:
    delivered_at: datetime | None  # authoritative source (carrier tracking)
    estimated_at: datetime | None
    days_late: int | None  # calendar days; None when not delivered
    handed_at: datetime | None
    latest_shipping_limit: datetime | None
    seller_late_handoff: bool
    conflicts: tuple[dict[str, Any], ...]


def _conflict(field_name: str, resolution: str) -> dict[str, Any]:
    return {"field": field_name, "sources": ["order", "shipment"],
            "selected_source": "shipment", "resolution_code": resolution}


def delivery_facts(
    order: dict[str, Any], shipment: dict[str, Any], items: list[dict[str, Any]]
) -> DeliveryFacts:
    """Lateness in calendar days; responsibility by hand-off vs latest shipping_limit_date."""
    conflicts = []
    order_delivered = parse_ts(order.get("order_delivered_customer_date"))
    delivered = parse_ts(shipment.get("delivered_at"))
    if order_delivered and delivered and order_delivered != delivered:
        conflicts.append(_conflict("delivery_date", "CARRIER_TRACKING_AUTHORITATIVE"))
    order_handed = parse_ts(order.get("order_delivered_carrier_date"))
    handed = parse_ts(shipment.get("handed_to_carrier_at"))
    if order_handed and handed and order_handed != handed:
        conflicts.append(_conflict("handed_to_carrier_date", "CARRIER_TRACKING_AUTHORITATIVE"))
    if delivered is None and shipment.get("status") == "delivered":
        delivered = order_delivered
    estimated = parse_ts(order.get("order_estimated_delivery_date")) or parse_ts(
        shipment.get("estimated_delivery_date"))
    limits = [ts for ts in (parse_ts(i.get("shipping_limit_date")) for i in items) if ts]
    latest_limit = max(limits) if limits else parse_ts(shipment.get("shipping_limit_date"))
    days_late = (delivered.date() - estimated.date()).days if delivered and estimated else None
    seller_late = bool(handed and latest_limit and handed > latest_limit)
    return DeliveryFacts(delivered, estimated, days_late, handed or order_handed, latest_limit,
                         seller_late, tuple(conflicts))


@dataclass(frozen=True)
class RefundFacts:
    refund_id: str
    status: str  # pending | failed | ...
    amount: float
    payment_reference: str | None
    within_sla: bool


def refund_facts(
    refunds: list[dict[str, Any]], received_at: str, processing_days: int
) -> RefundFacts | None:
    """The most relevant refund: a failed one first, otherwise the latest request."""
    if not refunds:
        return None
    ordered = sorted(refunds, key=lambda r: (r.get("status") != "failed",
                                             r.get("requested_at") or ""))
    chosen = ordered[0]
    requested = parse_ts(chosen.get("requested_at"))
    deadline = parse_ts(chosen.get("expected_by")) or (
        requested + timedelta(days=processing_days) if requested else None)
    received = parse_ts(received_at)
    within = bool(deadline and received and received <= deadline)
    return RefundFacts(chosen["refund_id"], str(chosen.get("status")), money(chosen["amount"]),
                       chosen.get("payment_reference"), within)


# --- findings ------------------------------------------------------------------------------


@dataclass(frozen=True)
class RefundLine:
    reason_code: str
    amount_brl: float
    entity_id: str | None


@dataclass(frozen=True)
class Finding:
    """What the coordinator concludes, before the verifier checks it."""

    primary_issue: str
    case_status: str
    confidence: float
    cause_codes: tuple[str, ...]
    parties: tuple[tuple[str, str | None], ...]
    refund_lines: tuple[RefundLine, ...]
    actions: tuple[str, ...]
    cited_tools: tuple[str, ...]  # evidence keys (tool or tool:topic) that support it
    entities: dict[str, tuple[str, ...]] = field(default_factory=dict)
    conflicts: tuple[dict[str, Any], ...] = ()

    @property
    def refund_total(self) -> float:
        return money(sum(line.amount_brl for line in self.refund_lines))


def insufficient(cause: str, cited: tuple[str, ...], order_ids: tuple[str, ...]) -> Finding:
    return Finding(
        "insufficient_evidence", "needs_investigation", LOW_CONFIDENCE, (cause,),
        (("unknown", None),), (), ("REQUEST_ORDER_VERIFICATION", "ESCALATE_TO_MANUAL_REVIEW"),
        cited, {"order_ids": order_ids},
    )


def unsupported(cause: str, cited: tuple[str, ...],
                entities: dict[str, tuple[str, ...]]) -> Finding:
    return Finding(
        "unsupported_claim", "no_action", CONTRADICTED_CLAIM, (cause,), (), (),
        ("EXPLAIN_EVIDENCE_TO_CUSTOMER",), cited, entities,
    )


def payment_finding(facts: PaymentFacts, order_id: str,
                    entities: dict[str, tuple[str, ...]]) -> Finding:
    cited = ("get_order", "get_order_items", "get_payments", "get_policy:payments")
    if facts.duplicates:
        lines = [RefundLine("DUPLICATE_CAPTURE_REFUND", money(c.value), c.payment_reference)
                 for c in facts.duplicates]
        if facts.overcharge > 0:
            lines.append(RefundLine("OVERCHARGE_REFUND", facts.overcharge, order_id))
        return Finding("duplicate_charge", "action_required", CONFIDENT, ("DUPLICATE_CAPTURE",),
                       (("payment_provider", None),), tuple(lines),
                       ("REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"), cited, entities)
    if facts.overcharge > 0:
        return Finding("payment_mismatch", "action_required", CONFIDENT,
                       ("CAPTURED_ABOVE_ORDER_TOTAL",), (("payment_provider", None),),
                       (RefundLine("OVERCHARGE_REFUND", facts.overcharge, order_id),),
                       ("REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"), cited, entities)
    matches = abs(facts.captured_total - facts.expected_total) <= MONEY_TOLERANCE
    if len(facts.captures) > 1 and matches:
        return Finding("valid_split_payment", "no_action", CONFIDENT, ("SPLIT_PAYMENT_VALID",),
                       (), (), ("EXPLAIN_SPLIT_PAYMENT",), cited, entities)
    return unsupported("PAYMENT_MATCHES_ORDER_TOTAL", cited, entities)


def late_finding(facts: DeliveryFacts, order_id: str, freight: float,
                 seller_ids: tuple[str, ...], carrier_id: str | None,
                 entities: dict[str, tuple[str, ...]]) -> Finding:
    cited = ["get_order", "get_order_items", "get_shipment", "get_policy:late_delivery"]
    if facts.conflicts:
        cited.append("get_policy:data_sources")
    confidence = CONFIDENT_WITH_CONFLICT if facts.conflicts else CONFIDENT
    if facts.days_late is None or facts.days_late <= 0:
        found = unsupported("DELIVERED_ON_TIME", tuple(cited), entities)
        return replace(found, conflicts=facts.conflicts)
    parties: tuple[tuple[str, str | None], ...]
    if facts.seller_late_handoff:
        issue, cause, action = ("late_delivery_seller", "SELLER_LATE_HANDOFF",
                                "FLAG_SELLER_LATE_HANDOFF")
        parties = tuple(("seller", s) for s in seller_ids) or (("seller", None),)
    else:
        issue, cause, action = ("late_delivery_logistics", "CARRIER_TRANSIT_DELAY",
                                "ESCALATE_TO_CARRIER")
        parties = (("logistics_provider", carrier_id),)
    return Finding(issue, "action_required", confidence, (cause,), parties[:5],
                   (RefundLine("LATE_DELIVERY_FREIGHT_REFUND", freight, order_id),),
                   ("REFUND_FREIGHT", action, "NOTIFY_CUSTOMER"), tuple(cited), entities,
                   facts.conflicts)


def not_received_finding(facts: DeliveryFacts, cited: tuple[str, ...],
                         entities: dict[str, tuple[str, ...]]) -> Finding:
    if facts.delivered_at is not None:
        return unsupported("DELIVERY_CONFIRMED_BY_CARRIER", cited, entities)
    return insufficient("DELIVERY_NOT_CONFIRMED", cited, entities.get("order_ids", ()))


def refund_record_finding(facts: RefundFacts, entities: dict[str, tuple[str, ...]]) -> Finding:
    cited = ("get_order", "get_refunds", "get_policy:refund_sla")
    if facts.status == "failed":
        return Finding("refund_failed", "action_required", CONFIDENT,
                       ("REFUND_FAILED_AT_PAYMENT_PROVIDER",), (("payment_provider", None),),
                       (RefundLine("REFUND_REISSUE", facts.amount, facts.refund_id),),
                       ("REISSUE_REFUND", "NOTIFY_CUSTOMER"), cited, entities)
    if facts.within_sla:
        return Finding("refund_pending", "no_action", CONFIDENT, ("REFUND_WITHIN_SLA",), (), (),
                       ("INFORM_EXPECTED_REFUND_DATE",), cited, entities)
    return Finding("refund_pending", "needs_investigation", 0.6, ("REFUND_PAST_SLA",),
                   (("payment_provider", None),), (), ("ESCALATE_OVERDUE_REFUND",), cited,
                   entities)


def paid_not_fulfilled_finding(status: str, captured: float, order_id: str,
                               seller_ids: tuple[str, ...],
                               entities: dict[str, tuple[str, ...]]) -> Finding:
    """Canceled or unavailable order whose payment was captured: refund all of it."""
    if status == "unavailable":
        issue, cause, reason = ("unavailable_order_paid", "ITEM_UNAVAILABLE_AFTER_PAYMENT",
                                "UNAVAILABLE_ORDER_REFUND")
        parties = tuple(("seller", s) for s in seller_ids) or (("platform", None),)
        cited: tuple[str, ...] = ("get_order", "get_order_items", "get_payments",
                                  "get_policy:refund")
    else:
        issue, cause, reason = ("canceled_order_paid", "ORDER_CANCELED_AFTER_PAYMENT",
                                "CANCELED_ORDER_REFUND")
        parties = (("platform", None),)
        cited = ("get_order", "get_payments", "get_policy:refund")
    if captured <= MONEY_TOLERANCE:
        return unsupported("NO_CAPTURED_PAYMENT", cited, entities)
    return Finding(issue, "action_required", CONFIDENT, (cause,), parties,
                   (RefundLine(reason, captured, order_id),),
                   ("REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"), cited, entities)
