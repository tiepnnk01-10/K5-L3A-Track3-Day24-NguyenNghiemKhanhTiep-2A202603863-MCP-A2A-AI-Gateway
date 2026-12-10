"""AG-UI stream tests: the real ``solve_case`` against the course's mock EvidenceService.

The mock runs in-process on a tiny hand-written world (one canceled-but-paid order), reached
through a real MCP client, so no server, network or course data is needed.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import EventType, RunAgentInput, UserMessage
from mcp import Client

from advanced.ag_ui.agent import AgentRuntime
from advanced.ag_ui.app import build_app
from evidence_mock.server import EvidenceService, build_server
from evidence_mock.world import WORLD_VERSION, World
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import EvidenceGateway
from student_agent.resilience import RetryPolicy

ROOT = Path(__file__).resolve().parents[3]
CASE_ID = "AGUI_CASE_1"
ORDER = "o_agui_1"
REQUIRED_EVENTS = {"case_received", "task_assigned", "handoff", "verification_completed",
                   "case_finalized"}
FAST = RetryPolicy(max_attempts=3, base_delay=0.001, max_delay=0.002, call_timeout=10)

CASE = {"case_id": CASE_ID, "channel": "email", "received_at": "2018-07-21T10:32:58Z",
        "customer_id": "c_agui", "referenced_order_ids": [ORDER],
        "customer_message": f"My order {ORDER} was canceled but I was still charged R$ 22.00. "
                            "Please refund me."}


def tiny_world() -> dict[str, Any]:
    return {
        "world_version": WORLD_VERSION,
        "orders": {ORDER: {"order_id": ORDER, "customer_id": "c_agui",
                           "order_status": "canceled",
                           "order_purchase_timestamp": "2018-07-10T10:00:00Z"}},
        "items": {ORDER: [{"item_id": f"{ORDER}#1", "product_id": "p1", "seller_id": "s1",
                           "price": 20.0, "freight_value": 2.0,
                           "shipping_limit_date": "2018-07-12T10:00:00Z"}]},
        "payments": {ORDER: [{"payment_reference": "pay_agui_1", "payment_sequential": 1,
                              "payment_type": "credit_card", "payment_value": 22.0,
                              "status": "captured"}]},
        "shipments": {}, "refunds": {},
        "sellers": {"s1": {"seller_id": "s1"}}, "customers": {"c_agui": {"customer_id": "c_agui"}},
        "products": {"p1": {"product_id": "p1"}},
        "policies": {"refund": {"canceled_or_unavailable_after_payment": "refund_full"},
                     "payments": {"split_payment": "valid", "duplicate_capture": "refund",
                                  "overcharge": "refund_difference"}},
        "case_scopes": {CASE_ID: {"order_ids": [ORDER]}},
    }


def make_runtime(tmp_path: Path, *, fault_rate: float = 0.0, seed: int = 7,
                 solver: Any = None) -> AgentRuntime:
    contracts = Contracts(ROOT / "contracts" / "schemas")
    service = EvidenceService(World(tiny_world()), None, fault_rate=fault_rate, seed=seed)

    @asynccontextmanager
    async def open_source() -> AsyncIterator[EvidenceGateway]:
        async with Client(build_server(service)) as client:
            yield EvidenceGateway(client, contracts)  # type: ignore[arg-type]

    def load_case(case_id: str) -> dict[str, Any]:
        if case_id != CASE_ID:
            raise LookupError(case_id)
        return copy.deepcopy(CASE)

    runtime = AgentRuntime(contracts=contracts, trace_path=tmp_path / "agui-trace.jsonl",
                           open_source=open_source, load_case=load_case, policy=FAST)
    if solver is not None:
        runtime.solver = solver
    return runtime


def run_input(thread: str, *, case_id: str | None = None,
              question: str | None = None) -> RunAgentInput:
    messages = [UserMessage(id="u1", role="user", content=question)] if question else []
    return RunAgentInput(thread_id=thread, run_id=f"run_{thread}_{bool(case_id)}", state={},
                         messages=messages, tools=[], context=[],
                         forwarded_props={"case_id": case_id} if case_id else {})


def collect(runtime: AgentRuntime, run: RunAgentInput) -> list[Any]:
    async def go() -> list[Any]:
        return [event async for event in runtime.run(run)]

    return asyncio.run(go())


def apply_patch(doc: Any, ops: list[Any]) -> Any:
    doc = copy.deepcopy(doc)
    for raw in ops:  # ag_ui parses ops into models; use their wire (JSON) form
        op = raw if isinstance(raw, dict) else raw.model_dump(mode="json", by_alias=True)
        *parents, last = op["path"].split("/")[1:]
        target = doc
        for part in parents:
            target = target[int(part)] if isinstance(target, list) else target[part]
        if isinstance(target, list) and last == "-":
            target.append(op["value"])
        elif isinstance(target, list):
            target[int(last)] = op["value"]
        else:
            target[last] = op["value"]
    return doc


def assert_order_rules(events: list[Any]) -> None:
    types = [e.type for e in events]
    assert types[0] == EventType.RUN_STARTED
    terminal = {EventType.RUN_FINISHED, EventType.RUN_ERROR}
    assert types[-1] in terminal and sum(t in terminal for t in types) == 1
    tool_calls: dict[str, list[EventType]] = {}
    messages: dict[str, list[EventType]] = {}
    open_steps: list[str] = []
    for event in events:
        if event.type.name.startswith("TOOL_CALL_"):
            tool_calls.setdefault(event.tool_call_id, []).append(event.type)
        elif event.type.name.startswith("TEXT_MESSAGE_"):
            messages.setdefault(event.message_id, []).append(event.type)
        elif event.type == EventType.STEP_STARTED:
            open_steps.append(event.step_name)
        elif event.type == EventType.STEP_FINISHED:
            assert event.step_name in open_steps
            open_steps.remove(event.step_name)
    assert not open_steps
    for sequence in tool_calls.values():
        assert sequence == [EventType.TOOL_CALL_START, EventType.TOOL_CALL_ARGS,
                            EventType.TOOL_CALL_END, EventType.TOOL_CALL_RESULT]
    for sequence in messages.values():
        assert sequence[0] == EventType.TEXT_MESSAGE_START
        assert sequence[-1] == EventType.TEXT_MESSAGE_END
        assert set(sequence[1:-1]) == {EventType.TEXT_MESSAGE_CONTENT}


def test_investigation_follows_event_order_rules(tmp_path: Path) -> None:
    events = collect(make_runtime(tmp_path), run_input("t1", case_id=CASE_ID))

    assert_order_rules(events)
    assert events[-1].type == EventType.RUN_FINISHED
    assert any(e.type == EventType.TOOL_CALL_START for e in events)
    assert any(e.type == EventType.STEP_STARTED for e in events)
    for result in (e for e in events if e.type == EventType.TOOL_CALL_RESULT):
        assert set(json.loads(result.content)) <= {"attempt", "evidence_ref", "domain", "found",
                                                   "error"}  # summary only, never data
    assert (tmp_path / "agui-trace.jsonl").is_file()


def test_snapshot_plus_deltas_rebuild_final_state(tmp_path: Path) -> None:
    events = collect(make_runtime(tmp_path), run_input("t2", case_id=CASE_ID))

    state: Any = None
    for event in events:
        if event.type == EventType.STATE_SNAPSHOT:
            state = event.snapshot
        elif event.type == EventType.STATE_DELTA:
            state = apply_patch(state, event.delta)

    assert state["status"] == "done"
    assert state["output"]["case_id"] == CASE_ID
    assert {row["event_type"] for row in state["timeline"]} >= REQUIRED_EVENTS


def test_follow_up_question_answered_from_thread_output(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    collect(runtime, run_input("t3", case_id=CASE_ID))
    refund = runtime.threads["t3"]["financial_resolution"]["recommended_refund_brl"]

    events = collect(runtime, run_input("t3", question="Hoàn bao nhiêu tiền?"))
    other = collect(runtime, run_input("other-thread", question="Hoàn bao nhiêu tiền?"))

    assert_order_rules(events)
    text = "".join(e.delta for e in events if e.type == EventType.TEXT_MESSAGE_CONTENT)
    assert str(refund) in text and "BRL" in text
    assert not any(e.type == EventType.TOOL_CALL_START for e in events)  # no new evidence
    other_text = "".join(e.delta for e in other if e.type == EventType.TEXT_MESSAGE_CONTENT)
    assert "chưa có kết quả" in other_text


@pytest.mark.parametrize("error", [NotImplementedError("solve_case is a stub"),
                                   KeyError("payment_value")])
def test_solver_error_ends_stream_with_run_error(tmp_path: Path, error: Exception) -> None:
    async def broken(case: dict[str, Any], gateway: Any, trace: Any) -> dict[str, Any]:
        trace.emit(case_id=case["case_id"], event_type="task_assigned", actor="coordinator",
                   target="order-agent", decision_code="LOOKUP_ORDER")
        await gateway.call("get_order", case_id=case["case_id"], order_id=ORDER)
        raise error

    events = collect(make_runtime(tmp_path, solver=broken), run_input("t4", case_id=CASE_ID))

    assert_order_rules(events)
    assert events[-1].type == EventType.RUN_ERROR
    assert type(error).__name__ in events[-1].message


def test_transient_faults_are_retried_and_visible(tmp_path: Path) -> None:
    events = collect(make_runtime(tmp_path, fault_rate=0.3, seed=3),
                     run_input("t5", case_id=CASE_ID))

    assert_order_rules(events)
    results = [json.loads(e.content) for e in events if e.type == EventType.TOOL_CALL_RESULT]
    assert any("error" in r for r in results)  # a failed attempt reached the UI
    assert any(r["attempt"] > 1 and "evidence_ref" in r for r in results)  # then succeeded
    assert events[-1].type == EventType.RUN_FINISHED


def test_http_endpoint_streams_sse(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    client = TestClient(build_app(make_runtime(tmp_path), ROOT))
    body = run_input("t6", case_id=CASE_ID).model_dump(by_alias=True, mode="json")
    response = client.post("/agent", json=body, headers={"accept": "text/event-stream"})
    frames = [json.loads(line[5:]) for line in response.text.splitlines()
              if line.startswith("data:")]

    assert response.headers["content-type"].startswith("text/event-stream")
    assert frames[0]["type"] == "RUN_STARTED" and frames[-1]["type"] == "RUN_FINISHED"
    assert client.post("/agent", json={"bad": 1}).status_code == 422
