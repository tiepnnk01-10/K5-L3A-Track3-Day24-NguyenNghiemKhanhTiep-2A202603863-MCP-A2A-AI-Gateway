"""Chat answers built only from a finished case output (rules, no LLM, nothing invented)."""

from __future__ import annotations

from typing import Any

MAX_REFS_SHOWN = 5

TOPICS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("responsibility", ("trách nhiệm", "ai chịu", "bên nào", "lỗi của", "responsib", "who")),
    ("refund", ("hoàn", "refund", "bao nhiêu", "tiền", "brl", "how much")),
    ("evidence", ("bằng chứng", "evidence", "nguồn", "chứng cứ", "source")),
    ("conflict", ("xung đột", "mâu thuẫn", "conflict")),
    ("action", ("làm gì", "hành động", "xử lý", "action", "next")),
)


def _topic(question: str) -> str:
    text = question.lower()
    for topic, keywords in TOPICS:
        if any(keyword in text for keyword in keywords):
            return topic
    return "summary"


def summary(output: dict[str, Any]) -> str:
    assessment = output["assessment"]
    refund = output["financial_resolution"]["recommended_refund_brl"]
    parties = _parties(output)
    return (f"{output['case_id']}: {assessment['primary_issue']} / {assessment['case_status']} "
            f"(confidence {assessment['confidence']}). Hoàn {refund} BRL. "
            f"Bên chịu trách nhiệm: {parties}. {len(output['evidence_refs'])} evidence_ref.")


def _refund(output: dict[str, Any]) -> str:
    money = output["financial_resolution"]
    lines = money["refund_lines"]
    if not lines:
        return f"Không đề xuất hoàn tiền (0 {money['currency']}) cho {output['case_id']}."
    detail = "; ".join(f"{line.get('reason_code')} {line.get('amount_brl')}" for line in lines)
    return f"Đề xuất hoàn {money['recommended_refund_brl']} {money['currency']}: {detail}."


def _parties(output: dict[str, Any]) -> str:
    parties = output["root_cause_analysis"]["responsible_parties"]
    names = ", ".join(p["party_type"] + (f" ({p['party_id']})" if p.get("party_id") else "")
                      for p in parties)
    return names or "không bên nào (không có lỗi cần quy trách nhiệm)"


def _responsibility(output: dict[str, Any]) -> str:
    names = _parties(output)
    causes = ", ".join(c["cause_code"] for c in output["root_cause_analysis"]["ranked_causes"])
    return f"Bên chịu trách nhiệm: {names}. Nguyên nhân: {causes}."


def _evidence(output: dict[str, Any]) -> str:
    refs = output["evidence_refs"]
    shown = ", ".join(refs[:MAX_REFS_SHOWN]) + (" ..." if len(refs) > MAX_REFS_SHOWN else "")
    return f"{len(refs)} evidence_ref: {shown or 'không có'}."


def _conflict(output: dict[str, Any]) -> str:
    conflicts = output["data_conflicts"]
    if not conflicts:
        return "Không có xung đột dữ liệu giữa các nguồn."
    return "Xung đột: " + "; ".join(
        f"{c.get('field')} ({', '.join(c.get('sources', []))})" for c in conflicts) + "."


def _action(output: dict[str, Any]) -> str:
    return "Hành động đề xuất: " + ", ".join(output["resolution_actions"]) + "."


ANSWERS = {"refund": _refund, "responsibility": _responsibility, "evidence": _evidence,
           "conflict": _conflict, "action": _action, "summary": summary}


def answer(question: str, output: dict[str, Any]) -> str:
    return ANSWERS[_topic(question)](output)
