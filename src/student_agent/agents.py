"""Specialist agents. Each agent may call only the MCP tools of its own domain.

Every agent follows the same observable protocol (see ARCHITECTURE.md):
``task_assigned`` (from the coordinator) -> ``tool_result_consumed`` (one per evidence used)
-> ``handoff`` (back to the coordinator, with a decision code).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .resilience import ResilientGateway
from .trace import TraceWriter

COORDINATOR = "coordinator"
ORDER_AGENT = "order-agent"
PAYMENT_AGENT = "payment-agent"
SHIPMENT_AGENT = "shipment-agent"
REFUND_AGENT = "refund-agent"
POLICY_AGENT = "policy-agent"
VERIFIER = "verifier"

# Least privilege: the tools each agent is allowed to call.
TOOL_PERMISSIONS: dict[str, frozenset[str]] = {
    ORDER_AGENT: frozenset({"get_order", "get_order_items", "get_seller", "get_product",
                            "get_customer"}),
    PAYMENT_AGENT: frozenset({"get_payments"}),
    SHIPMENT_AGENT: frozenset({"get_shipment"}),
    REFUND_AGENT: frozenset({"get_refunds"}),
    POLICY_AGENT: frozenset({"get_policy"}),
}
EXPECTED_DOMAIN = {
    "get_order": "order", "get_order_items": "item", "get_payments": "payment",
    "get_shipment": "shipment", "get_refunds": "refund", "get_seller": "seller",
    "get_customer": "customer", "get_product": "product", "get_policy": "policy",
}
# Policy rules each conclusion depends on: a missing rule means we may not conclude.
REQUIRED_POLICY_KEYS = {
    "refund": ("canceled_or_unavailable_after_payment",),
    "late_delivery": ("definition", "compensation", "responsibility"),
    "refund_sla": ("processing_days", "pending_within_sla", "failed_refund"),
    "payments": ("split_payment", "duplicate_capture", "overcharge"),
    "data_sources": ("delivery_date",),
}


class PermissionDenied(RuntimeError):
    pass


class InvalidEvidence(ValueError):
    pass


@dataclass
class CaseContext:
    """Per-case state: evidence received in *this* case only, keyed by tool (or tool:topic)."""

    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    evidence: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def case_id(self) -> str:
        return self.case["case_id"]

    def emit(self, event_type: str, actor: str, **fields: Any) -> None:
        self.trace.emit(case_id=self.case_id, event_type=event_type, actor=actor, **fields)

    def assign(self, agent: str, code: str,
               attributes: dict[str, str | int | float | bool | None] | None = None) -> None:
        self.emit("task_assigned", COORDINATOR, target=agent, decision_code=code,
                  attributes=attributes)

    def handoff(self, agent: str, code: str, keys: tuple[str, ...] = ()) -> None:
        refs = [r for r in (self.ref(k) for k in keys) if r]
        self.emit("handoff", agent, target=COORDINATOR, decision_code=code,
                  evidence_refs=refs or None)

    def ref(self, key: str) -> str | None:
        found = self.evidence.get(key)
        return found["evidence_ref"] if found else None

    async def fetch(self, agent: str, tool: str, key: str | None = None,
                    **arguments: str) -> dict[str, Any]:
        """Call one tool for ``agent``, validate the envelope, record consumption, return data."""
        if tool not in TOOL_PERMISSIONS.get(agent, frozenset()):
            raise PermissionDenied(f"{agent} may not call {tool}")
        evidence = await self.gateway.call(tool, case_id=self.case_id, **arguments)
        if evidence.get("domain") != EXPECTED_DOMAIN[tool] or not isinstance(
                evidence.get("data"), dict):
            raise InvalidEvidence(f"{tool} returned evidence outside its domain")
        self.evidence[key or tool] = evidence
        self.emit("tool_result_consumed", agent, tool_name=tool,
                  evidence_refs=[evidence["evidence_ref"]])
        return evidence["data"]


def found(data: dict[str, Any]) -> bool:
    return data.get("found", True) is not False


# --- specialist agents ---------------------------------------------------------------------


async def order_agent(ctx: CaseContext, order_id: str, claim_type: str) -> dict[str, Any]:
    ctx.assign(ORDER_AGENT, "LOOKUP_ORDER", {"claim_type": claim_type})
    order = await ctx.fetch(ORDER_AGENT, "get_order", order_id=order_id)
    code = f"ORDER_{str(order.get('order_status', 'UNKNOWN')).upper()}" if found(
        order) else "ORDER_NOT_FOUND"
    ctx.handoff(ORDER_AGENT, code, ("get_order",))
    return order


async def items_agent(ctx: CaseContext, order_id: str) -> list[dict[str, Any]]:
    ctx.assign(ORDER_AGENT, "LOOKUP_ITEMS")
    data = await ctx.fetch(ORDER_AGENT, "get_order_items", order_id=order_id)
    items = list(data.get("items") or [])
    ctx.handoff(ORDER_AGENT, f"ITEMS_FOUND_{len(items)}" if items else "NO_ITEMS",
                ("get_order_items",))
    return items


async def payment_agent(ctx: CaseContext, order_id: str) -> list[dict[str, Any]]:
    ctx.assign(PAYMENT_AGENT, "CHECK_PAYMENTS")
    data = await ctx.fetch(PAYMENT_AGENT, "get_payments", order_id=order_id)
    payments = list(data.get("payments") or [])
    ctx.handoff(PAYMENT_AGENT, f"CAPTURES_FOUND_{len(payments)}" if payments else "NO_CAPTURES",
                ("get_payments",))
    return payments


async def shipment_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign(SHIPMENT_AGENT, "CHECK_SHIPMENT")
    shipment = await ctx.fetch(SHIPMENT_AGENT, "get_shipment", order_id=order_id)
    code = f"SHIPMENT_{str(shipment.get('status', 'UNKNOWN')).upper()}" if found(
        shipment) else "SHIPMENT_NOT_FOUND"
    ctx.handoff(SHIPMENT_AGENT, code, ("get_shipment",))
    return shipment


async def refund_agent(ctx: CaseContext, order_id: str) -> list[dict[str, Any]]:
    ctx.assign(REFUND_AGENT, "CHECK_REFUNDS")
    data = await ctx.fetch(REFUND_AGENT, "get_refunds", order_id=order_id)
    refunds = list(data.get("refunds") or [])
    statuses = sorted({str(r.get("status", "unknown")).upper() for r in refunds})
    ctx.handoff(REFUND_AGENT, "REFUND_" + "_".join(statuses) if refunds else "NO_REFUND",
                ("get_refunds",))
    return refunds


async def policy_agent(ctx: CaseContext, topic: str) -> dict[str, Any] | None:
    """Fetch a policy; returns ``None`` when it lacks a rule the conclusion depends on."""
    key = f"get_policy:{topic}"
    ctx.assign(POLICY_AGENT, f"LOOKUP_POLICY_{topic.upper()}")
    policy = await ctx.fetch(POLICY_AGENT, "get_policy", key, topic=topic)
    missing = [k for k in REQUIRED_POLICY_KEYS.get(topic, ()) if k not in policy]
    code = f"POLICY_{topic.upper()}_" + ("INCOMPLETE" if missing else "APPLIED")
    ctx.emit("policy_decided", POLICY_AGENT, decision_code=code,
             evidence_refs=[ctx.ref(key)] if ctx.ref(key) else None)
    ctx.handoff(POLICY_AGENT, code, (key,))
    return None if missing else policy
