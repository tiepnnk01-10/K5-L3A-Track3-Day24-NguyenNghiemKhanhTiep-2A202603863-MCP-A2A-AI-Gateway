"""AG-UI runtime: run the student's ``solve_case`` and stream what it does as AG-UI events.

``solve_case`` is not modified. Two observers sit around it:

- ``ObservingSource`` wraps the raw evidence source *inside* ``ResilientGateway``, so each
  attempt (retries included) becomes ``TOOL_CALL_START`` → ``ARGS`` → ``END`` → ``RESULT``.
  The result carries only ``{evidence_ref, domain, found}``, never the evidence data.
- ``ObservingTrace`` writes the trace as usual (to a demo-only file) and turns every event into
  ``STATE_DELTA add /timeline/-``; ``task_assigned`` / ``handoff`` become ``STEP_STARTED`` /
  ``STEP_FINISHED``.

A run with ``forwardedProps.case_id`` investigates; a run without it is a chat turn answered
from the output already stored for that ``threadId`` (rules only, no LLM).
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.contracts import Contracts
from student_agent.fallback import emit_fallback_trace, insufficient_evidence_output
from student_agent.resilience import EvidenceSource, GatewayError, ResilientGateway, RetryPolicy
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

from .answers import answer, summary

CASE_ID_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9_-]{2,63}$")
TIMELINE_KEYS = ("occurred_at", "actor", "event_type", "target", "decision_code", "tool_name",
                 "evidence_refs")
ERROR_TEXT_LIMIT = 160
CHUNK = 48  # characters per TEXT_MESSAGE_CONTENT delta

Solver = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
SourceFactory = Callable[[], AbstractAsyncContextManager[EvidenceSource]]
_DONE = object()


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class ObservingSource:
    """Same interface as ``EvidenceGateway``; reports every attempt that reaches the server."""

    def __init__(self, inner: EvidenceSource, queue: asyncio.Queue[Any]) -> None:
        self._inner = inner
        self._queue = queue
        self._attempts: dict[str, int] = {}
        self.failed_attempts = 0

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        key = json.dumps([tool_name, case_id, arguments], sort_keys=True)
        attempt = self._attempts[key] = self._attempts.get(key, 0) + 1
        call_id = _id("tc")
        put = self._queue.put_nowait
        put(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        put(ToolCallArgsEvent(tool_call_id=call_id,
                              delta=json.dumps({"case_id": case_id, **arguments})))
        put(ToolCallEndEvent(tool_call_id=call_id))
        result: dict[str, Any] = {"attempt": attempt, "error": "cancelled"}
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
            result = {"attempt": attempt, "evidence_ref": evidence.get("evidence_ref"),
                      "domain": evidence.get("domain"), "found": not evidence.get("warnings")}
            return evidence
        except Exception as exc:
            self.failed_attempts += 1
            result = {"attempt": attempt,
                      "error": (str(exc) or type(exc).__name__)[:ERROR_TEXT_LIMIT]}
            put(StateDeltaEvent(delta=[{"op": "replace", "path": "/failed_attempts",
                                        "value": self.failed_attempts}]))
            raise
        finally:  # every START gets its RESULT, even on error or cancellation
            put(ToolCallResultEvent(message_id=_id("msg"), tool_call_id=call_id,
                                    content=json.dumps(result), role="tool"))


class ObservingTrace:
    """Writes trace events like ``TraceWriter`` and mirrors them as AG-UI events."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue[Any]) -> None:
        self._inner = inner
        self._queue = queue
        self._open: dict[str, list[str]] = {}  # agent -> stack of open step names
        self._steps = 0

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        row = {key: event[key] for key in TIMELINE_KEYS if key in event}
        put = self._queue.put_nowait
        if event["event_type"] == "task_assigned" and event.get("target"):
            self._steps += 1
            name = f"{event['target']}#{self._steps}"
            self._open.setdefault(event["target"], []).append(name)
            put(StepStartedEvent(step_name=name))
        put(StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-", "value": row}]))
        if event["event_type"] == "handoff" and self._open.get(event["actor"]):
            put(StepFinishedEvent(step_name=self._open[event["actor"]].pop()))
        return event

    def close_open_steps(self) -> None:
        for stack in self._open.values():
            while stack:
                self._queue.put_nowait(StepFinishedEvent(step_name=stack.pop()))


@dataclass
class AgentRuntime:
    contracts: Contracts
    trace_path: Path
    open_source: SourceFactory
    load_case: Callable[[str], dict[str, Any]]
    solver: Solver = solve_case
    policy: RetryPolicy = field(default_factory=RetryPolicy)
    threads: dict[str, dict[str, Any]] = field(default_factory=dict)

    async def run(self, run: RunAgentInput) -> AsyncIterator[BaseEvent]:
        yield RunStartedEvent(thread_id=run.thread_id, run_id=run.run_id)
        props = run.forwarded_props if isinstance(run.forwarded_props, dict) else {}
        case_id = props.get("case_id")
        try:
            if case_id is not None:
                async for event in self._investigate(str(case_id), run.thread_id):
                    yield event
            else:
                for event in self._chat(run):
                    yield event
        except Exception as exc:  # solver bug, NotImplementedError, contract violation...
            cause = _root_cause(exc)
            yield RunErrorEvent(message=f"{type(cause).__name__}: {cause}"[:300],
                                code="SOLVER_ERROR")
            return
        yield RunFinishedEvent(thread_id=run.thread_id, run_id=run.run_id,
                               result={"case_id": case_id} if case_id else None)

    async def _investigate(self, case_id: str, thread_id: str) -> AsyncIterator[BaseEvent]:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ValueError(f"invalid case_id {case_id!r}")
        case = self.load_case(case_id)
        yield StateSnapshotEvent(snapshot={"case_id": case_id, "status": "running",
                                           "failed_attempts": 0, "timeline": [],
                                           "output": None})
        queue: asyncio.Queue[Any] = asyncio.Queue()
        trace = ObservingTrace(TraceWriter(self.trace_path, self.contracts), queue)
        task = asyncio.create_task(self._solve(case, trace, queue))
        try:
            while (item := await queue.get()) is not _DONE:
                yield item
            output = task.result()  # re-raises the solver's exception
        finally:
            if not task.done():  # client went away: stop the investigation
                task.cancel()
        self.threads[thread_id] = output
        yield StateDeltaEvent(delta=[{"op": "replace", "path": "/output", "value": output},
                                     {"op": "replace", "path": "/status", "value": "done"}])
        for event in _text(summary(output)):
            yield event

    async def _solve(self, case: dict[str, Any], trace: ObservingTrace,
                     queue: asyncio.Queue[Any]) -> dict[str, Any]:
        case_id = case["case_id"]
        try:
            async with self.open_source() as raw:
                gateway = ResilientGateway(ObservingSource(raw, queue), self.policy)
                trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                try:
                    output = await self.solver(case, gateway, trace)
                except GatewayError as exc:  # same fallback as the CLI: never a guess
                    output = insufficient_evidence_output(case_id, reason=f"TOOL_{exc.kind}")
                    emit_fallback_trace(trace, case_id, f"TOOL_{exc.kind}")
                finally:
                    gateway.forget_case(case_id)
                self.contracts.validate_output(output, f"agui output {case_id}")
                if output.get("case_id") != case_id:
                    raise ValueError(f"solver returned a mismatched case_id for {case_id}")
                trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
                return output
        finally:
            trace.close_open_steps()
            queue.put_nowait(_DONE)

    def _chat(self, run: RunAgentInput) -> list[BaseEvent]:
        question = next((m.content for m in reversed(run.messages)
                         if m.role == "user" and isinstance(m.content, str)), "")
        output = self.threads.get(run.thread_id)
        if output is None:
            text = "Thread này chưa có kết quả điều tra. Hãy chọn một case trước."
        else:
            text = answer(question, output)
        return _text(text)


def _root_cause(exc: BaseException) -> BaseException:
    """The MCP client's task group wraps errors in ExceptionGroups: report the real one."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _text(text: str) -> list[BaseEvent]:
    message_id = _id("msg")
    chunks = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)] or [" "]
    return [TextMessageStartEvent(message_id=message_id, role="assistant"),
            *(TextMessageContentEvent(message_id=message_id, delta=c) for c in chunks),
            TextMessageEndEvent(message_id=message_id)]
