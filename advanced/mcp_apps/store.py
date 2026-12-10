"""Read-only view of ``outputs/`` and ``traces/`` plus the append-only ``review/flags.jsonl``.

Nothing here talks to the Evidence Gateway or creates evidence refs: the review server only reads
what ``day24 run`` already produced, and records human flags in a separate file.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from student_agent.cases import CASE_ID_PATTERN

REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
TIMELINE_FIELDS = ("occurred_at", "actor", "event_type", "target", "decision_code", "tool_name")


class ReviewError(ValueError):
    """A request the review server refuses (bad id, unknown case, bad reason code)."""


def require_case_id(case_id: str) -> str:
    """Validate before touching the file system: blocks ``../secrets`` and friends."""
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ReviewError(f"invalid case_id {case_id!r}")
    return case_id


def require_reason_code(reason_code: str) -> str:
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ReviewError(f"invalid reason_code {reason_code!r}: expected ^[A-Z][A-Z0-9_]{{2,79}}$")
    return reason_code


@dataclass(frozen=True)
class CaseStore:
    root: Path

    @property
    def outputs_dir(self) -> Path:
        return self.root / "outputs"

    @property
    def trace_path(self) -> Path:
        return self.root / "traces" / "trace.jsonl"

    @property
    def flags_path(self) -> Path:
        return self.root / "review" / "flags.jsonl"

    def case_ids(self) -> list[str]:
        return sorted(p.stem for p in self.outputs_dir.glob("*.json")
                      if CASE_ID_PATTERN.fullmatch(p.stem))

    def output(self, case_id: str) -> dict[str, Any]:
        path = self.outputs_dir / f"{require_case_id(case_id)}.json"
        if not path.is_file():
            raise ReviewError(f"no output for {case_id}: run `day24 run` first")
        return json.loads(path.read_text(encoding="utf-8"))

    def trace_events(self, case_id: str) -> list[dict[str, Any]]:
        require_case_id(case_id)
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    event = json.loads(line)
                    if event.get("case_id") == case_id:
                        events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        with self.flags_path.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def add_flag(self, case_id: str, reason_code: str) -> tuple[dict[str, Any], bool]:
        """Idempotent: one line per ``(case_id, reason_code)``. Returns (flag, created)."""
        self.output(case_id)  # validates the id and that the case exists
        require_reason_code(reason_code)
        for flag in self.flags():
            if flag["case_id"] == case_id and flag["reason_code"] == reason_code:
                return flag, False
        flag = {"case_id": case_id, "reason_code": reason_code,
                "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
        self.flags_path.parent.mkdir(parents=True, exist_ok=True)
        with self.flags_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(flag, ensure_ascii=False) + "\n")
        return flag, True


def review(store: CaseStore, case_id: str) -> dict[str, Any]:
    """Everything a reviewer needs for one case, with evidence linked to the agents that used it."""
    output = store.output(case_id)
    events = store.trace_events(case_id)
    consumers: dict[str, list[str]] = {}
    for event in events:
        if event.get("event_type") == "tool_result_consumed":
            for ref in event.get("evidence_refs") or []:
                consumers.setdefault(ref, [])
                if event["actor"] not in consumers[ref]:
                    consumers[ref].append(event["actor"])
    evidence = [{"evidence_ref": ref, "consumed_by": consumers.get(ref, []),
                 "linked": ref in consumers} for ref in output.get("evidence_refs", [])]
    finance = output.get("financial_resolution", {})
    return {
        "case_id": case_id,
        "assessment": output.get("assessment", {}),
        "recommended_refund_brl": finance.get("recommended_refund_brl", 0),
        "refund_lines": finance.get("refund_lines", []),
        "responsible_parties": output.get("root_cause_analysis", {}).get("responsible_parties", []),
        "data_conflicts": output.get("data_conflicts", []),
        "resolution_actions": output.get("resolution_actions", []),
        "timeline": [{key: event.get(key) for key in TIMELINE_FIELDS} for event in events],
        "evidence": evidence,
        "unlinked_refs": [item["evidence_ref"] for item in evidence if not item["linked"]],
        "flags": [f["reason_code"] for f in store.flags() if f["case_id"] == case_id],
    }


def summary_text(data: dict[str, Any]) -> str:
    """Plain-text fallback for hosts that do not render MCP Apps."""
    assessment = data["assessment"]
    parties = ", ".join(p.get("party_type", "?") for p in data["responsible_parties"]) or "none"
    return (f"{data['case_id']}: {assessment.get('primary_issue')} / "
            f"{assessment.get('case_status')} (confidence {assessment.get('confidence')}); "
            f"refund {data['recommended_refund_brl']} BRL; responsible: {parties}; "
            f"{len(data['evidence'])} evidence refs, {len(data['unlinked_refs'])} unlinked; "
            f"{len(data['timeline'])} trace events; flags: {data['flags'] or 'none'}")
