"""In-process tests of the case-review MCP Apps server (``from mcp import Client``)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from advanced.mcp_apps.server import UI_URI, build_server

LINKED = "ev_MOCK_" + "a" * 32
UNLINKED = "ev_MOCK_" + "b" * 32


def _event(event_type: str, actor: str, **extra: Any) -> dict[str, Any]:
    return {"schema_version": "day24-trace-event-v1", "event_id": f"evt_{event_type}_{actor}x",
            "case_id": "CASE_A", "event_type": event_type,
            "occurred_at": "2026-12-10T04:38:41Z", "actor": actor, **extra}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "case_id": "CASE_A",
        "assessment": {"primary_issue": "duplicate_charge", "case_status": "action_required",
                       "confidence": 0.9},
        "root_cause_analysis": {"ranked_causes": [], "responsible_parties": [
            {"party_type": "payment_provider", "party_id": None}]},
        "evidence_refs": [LINKED, UNLINKED],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 10.0,
                                 "refund_lines": [{"reason_code": "DUPLICATE_CAPTURE_REFUND",
                                                   "amount_brl": 10.0, "entity_id": "pay_1"}]},
        "resolution_actions": ["REFUND_DUPLICATE_CAPTURE"],
    }
    (tmp_path / "outputs" / "CASE_A.json").write_text(json.dumps(output), encoding="utf-8")
    events = [_event("case_received", "coordinator"),
              _event("task_assigned", "coordinator", target="payment-agent"),
              _event("tool_result_consumed", "payment-agent", tool_name="get_payments",
                     evidence_refs=[LINKED]),
              _event("case_finalized", "coordinator")]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return tmp_path


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_tools_advertise_ui_resource_and_app_only_flag(root: Path) -> None:
    async def check() -> None:
        async with Client(build_server(root)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
            assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
            assert {"list_cases", "list_flagged"} <= set(tools)
    _run(check())


def test_ui_resource_is_html_with_app_mime(root: Path) -> None:
    async def check() -> None:
        async with Client(build_server(root)) as client:
            content = (await client.read_resource(UI_URI)).contents[0]
            assert content.mime_type == "text/html;profile=mcp-app"
            assert "ui/initialize" in content.text
            assert ".innerHTML" not in content.text  # data rendered with textContent only
            assert "<script src=" not in content.text  # self-contained, no CDN
    _run(check())


def test_review_case_detects_unlinked_evidence(root: Path) -> None:
    async def check() -> None:
        async with Client(build_server(root)) as client:
            result = await client.call_tool("review_case", {"case_id": "CASE_A"})
            data = result.structured_content
            assert not result.is_error
            assert data["unlinked_refs"] == [UNLINKED]
            linked = next(e for e in data["evidence"] if e["evidence_ref"] == LINKED)
            assert linked["consumed_by"] == ["payment-agent"]
            assert [t["event_type"] for t in data["timeline"]][0] == "case_received"
            assert "1 unlinked" in result.content[0].text  # text fallback for non-App hosts
    _run(check())


@pytest.mark.parametrize("bad_id", ["../secrets", "..\\secrets", "case_a", ""])
def test_path_traversal_case_ids_are_rejected(root: Path, bad_id: str) -> None:
    async def check() -> None:
        async with Client(build_server(root)) as client:
            result = await client.call_tool("review_case", {"case_id": bad_id})
            assert result.is_error
            assert "invalid case_id" in result.content[0].text
    _run(check())


def test_flag_case_is_idempotent_and_never_touches_outputs(root: Path) -> None:
    before = (root / "outputs" / "CASE_A.json").read_bytes()

    async def check() -> None:
        async with Client(build_server(root)) as client:
            args = {"case_id": "CASE_A", "reason_code": "NEEDS_SECOND_LOOK"}
            first = await client.call_tool("flag_case", args)
            second = await client.call_tool("flag_case", args)
            assert first.structured_content["created"] is True
            assert second.structured_content["created"] is False
            flagged = await client.call_tool("list_flagged", {})
            assert len(flagged.structured_content["flags"]) == 1
            bad = await client.call_tool("flag_case", {"case_id": "CASE_A", "reason_code": "x"})
            assert bad.is_error
    _run(check())
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert (root / "outputs" / "CASE_A.json").read_bytes() == before


def test_list_cases_reads_outputs(root: Path) -> None:
    async def check() -> None:
        async with Client(build_server(root)) as client:
            result = await client.call_tool("list_cases", {})
            assert result.structured_content["cases"][0]["case_id"] == "CASE_A"
    _run(check())
