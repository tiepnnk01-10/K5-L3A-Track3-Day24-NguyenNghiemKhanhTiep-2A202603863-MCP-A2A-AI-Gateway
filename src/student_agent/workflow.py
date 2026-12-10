"""Coordinator of the L3A multi-agent workflow.

Flow of one case: read the claim (rules) -> order agent -> route to the specialist agents the
claim and the order status call for -> policy agent -> business rules (``rules.py``) ->
verifier (``verifier.py``) -> output. The coordinator itself never calls an MCP tool.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any

from .agents import (
    ORDER_AGENT,
    CaseContext,
    found,
    items_agent,
    order_agent,
    payment_agent,
    policy_agent,
    refund_agent,
    shipment_agent,
)
from .claims import DELIVERY_CLAIMS, PAYMENT_CLAIMS, Claim, ClaimType, read_claim
from .resilience import ResilientGateway
from .rules import (
    Finding,
    delivery_facts,
    freight_total,
    insufficient,
    late_finding,
    money,
    not_received_finding,
    paid_not_fulfilled_finding,
    parse_ts,
    payment_facts,
    payment_finding,
    refund_facts,
    refund_record_finding,
    unsupported,
)
from .trace import TraceWriter
from .verifier import to_output, verify

Entities = dict[str, tuple[str, ...]]
NOT_FULFILLED = ("canceled", "unavailable")


def _ids(rows: list[dict[str, Any]], key: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(row[key]) for row in rows if row.get(key)))


async def _seller_profiles(ctx: CaseContext, seller_ids: tuple[str, ...]) -> tuple[str, ...]:
    """Order agent confirms each seller exists; returns the evidence keys it consumed."""
    keys = []
    for seller_id in seller_ids:
        key = f"get_seller:{seller_id}"
        await ctx.fetch(ORDER_AGENT, "get_seller", key, seller_id=seller_id)
        keys.append(key)
    return tuple(keys)


async def _refund_record(ctx: CaseContext, order_id: str,
                         refunds: list[dict[str, Any]]) -> Finding:
    policy = await policy_agent(ctx, "refund_sla")
    if policy is None:
        return insufficient("REFUND_SLA_POLICY_INCOMPLETE", ("get_refunds",), (order_id,))
    facts = refund_facts(refunds, ctx.case.get("received_at", ""),
                         int(policy["processing_days"]))
    entities: Entities = {"order_ids": (order_id,), "payment_references": tuple(
        ref for ref in (facts.payment_reference,) if ref)}
    return refund_record_finding(facts, entities)


async def _paid_not_fulfilled(ctx: CaseContext, order_id: str, status: str) -> Finding:
    """Canceled / unavailable order: a refund already in flight, or a captured payment."""
    refunds = await refund_agent(ctx, order_id)
    if refunds:
        return await _refund_record(ctx, order_id, refunds)
    payments = await payment_agent(ctx, order_id)
    items = await items_agent(ctx, order_id) if status == "unavailable" else []
    sellers = _ids(items, "seller_id")
    seller_keys = await _seller_profiles(ctx, sellers)
    if await policy_agent(ctx, "refund") is None:
        return insufficient("REFUND_POLICY_INCOMPLETE", ("get_order",), (order_id,))
    captured = money(sum(float(p["payment_value"]) for p in payments
                         if p.get("status", "captured") == "captured"))
    entities: Entities = {"order_ids": (order_id,), "item_ids": _ids(items, "item_id"),
                          "seller_ids": sellers,
                          "payment_references": _ids(payments, "payment_reference")}
    finding = paid_not_fulfilled_finding(status, captured, order_id, sellers, entities)
    return replace(finding, cited_tools=finding.cited_tools + seller_keys)


def _late_sellers(items: list[dict[str, Any]], handed_at: datetime | None) -> tuple[str, ...]:
    """Sellers whose item shipping_limit_date had passed when the order reached the carrier."""
    if handed_at is None:
        return ()
    late = [i for i in items
            if (limit := parse_ts(i.get("shipping_limit_date"))) and limit < handed_at]
    return _ids(late, "seller_id")


async def _delivery(ctx: CaseContext, claim: Claim, order: dict[str, Any],
                    order_id: str) -> Finding:
    items = await items_agent(ctx, order_id)
    shipment = await shipment_agent(ctx, order_id)
    if not found(shipment):
        return insufficient("SHIPMENT_NOT_FOUND", ("get_order", "get_shipment"), (order_id,))
    if await policy_agent(ctx, "late_delivery") is None:
        return insufficient("LATE_DELIVERY_POLICY_INCOMPLETE", ("get_shipment",), (order_id,))
    facts = delivery_facts(order, shipment, items)
    if facts.conflicts and await policy_agent(ctx, "data_sources") is None:
        return insufficient("DATA_SOURCE_POLICY_INCOMPLETE", ("get_shipment",), (order_id,))
    sellers = _late_sellers(items, facts.handed_at) if facts.seller_late_handoff else ()
    entities: Entities = {"order_ids": (order_id,), "item_ids": _ids(items, "item_id"),
                          "seller_ids": sellers,
                          "shipment_ids": _ids([shipment], "shipment_id")}
    if claim.claim_type is ClaimType.NOT_RECEIVED:
        cited = ("get_order", "get_shipment", "get_policy:late_delivery")
        return not_received_finding(facts, cited, entities)
    return late_finding(facts, order_id, freight_total(items), sellers,
                        shipment.get("carrier_id"), entities)


async def _payments(ctx: CaseContext, order_id: str) -> Finding:
    items = await items_agent(ctx, order_id)
    payments = await payment_agent(ctx, order_id)
    if await policy_agent(ctx, "payments") is None:
        return insufficient("PAYMENTS_POLICY_INCOMPLETE", ("get_payments",), (order_id,))
    entities: Entities = {"order_ids": (order_id,), "item_ids": _ids(items, "item_id"),
                          "payment_references": _ids(payments, "payment_reference")}
    return payment_finding(payment_facts(payments, items), order_id, entities)


async def _investigate(ctx: CaseContext, claim: Claim, order: dict[str, Any],
                       order_id: str) -> Finding:
    """The routing decision: which specialists to ask, given the claim and the order status."""
    status = str(order.get("order_status", "")).lower()
    if status in NOT_FULFILLED:
        return await _paid_not_fulfilled(ctx, order_id, status)
    if claim.claim_type in DELIVERY_CLAIMS:
        return await _delivery(ctx, claim, order, order_id)
    if claim.claim_type in PAYMENT_CLAIMS:
        return await _payments(ctx, order_id)
    if claim.claim_type is ClaimType.UNKNOWN:
        finding = await _payments(ctx, order_id)
        if finding.primary_issue != "unsupported_claim":
            return finding
        return await _delivery(ctx, claim, order, order_id)
    # Claim of cancellation / unavailability / pending refund, but the order was fulfilled.
    refunds = await refund_agent(ctx, order_id)
    if refunds:
        return await _refund_record(ctx, order_id, refunds)
    return unsupported(f"ORDER_STATUS_{status.upper() or 'UNKNOWN'}", ("get_order",),
                       {"order_ids": (order_id,)})


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator: route the case to specialist agents, then verify before finalizing.

    ``gateway.call`` raises ``GatewayError`` when a source stays unreachable after retries;
    the CLI then records an ``insufficient_evidence`` fallback for this case (never a guess).
    """
    ctx = CaseContext(case, gateway, trace)
    claim = read_claim(case.get("customer_message", ""))
    referenced = case.get("referenced_order_ids") or []
    order_id = referenced[0] if referenced else None
    if order_id is None:
        finding = insufficient("NO_ORDER_REFERENCED", (), ())
    else:
        order = await order_agent(ctx, order_id, claim.claim_type.value)
        if not found(order):
            finding = insufficient("ORDER_NOT_FOUND", ("get_order",), (order_id,))
        else:
            finding = await _investigate(ctx, claim, order, order_id)
    return to_output(verify(finding, ctx, order_id), ctx)
