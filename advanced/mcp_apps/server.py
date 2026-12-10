"""``case-review``: an MCP Apps server for human review of agent outputs before submission.

Tools
- ``review_case(case_id)``  -> UI ``ui://case-review/review.html`` + structuredContent
- ``flag_case(case_id, reason_code)``  -> UI-only (``_meta.ui.visibility = ["app"]``), idempotent
- ``list_cases()``, ``list_flagged()``  -> for the model

Run over Streamable HTTP:  ``python -m advanced.mcp_apps.server --port 8002``
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent

from .store import CaseStore, ReviewError, review, summary_text

UI_URI = "ui://case-review/review.html"
HTML_PATH = Path(__file__).with_name("review.html")
REPO_ROOT = Path(__file__).resolve().parents[2]


def _result(text: str, structured: dict[str, Any]) -> CallToolResult:
    """Text for hosts without MCP Apps, structuredContent for the UI."""
    return CallToolResult(content=[TextContent(type="text", text=text)],
                          structured_content=structured)


def build_server(root: Path = REPO_ROOT) -> MCPServer:
    store = CaseStore(root.resolve())
    apps = Apps()

    @apps.tool(resource_uri=UI_URI, name="review_case",
               description="Review one case: assessment, refund, trace timeline and which agent "
                           "consumed each evidence_ref. Read-only.")
    def review_case(case_id: str) -> CallToolResult:
        try:
            data = review(store, case_id)
        except ReviewError as exc:
            raise ToolError(str(exc)) from exc
        return _result(summary_text(data), data)

    @apps.tool(resource_uri=UI_URI, visibility=["app"], name="flag_case",
               description="Flag a case for a second look (called by the review UI only). "
                           "Idempotent; writes review/flags.jsonl, never outputs/.")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        try:
            flag, created = store.add_flag(case_id, reason_code)
        except ReviewError as exc:
            raise ToolError(str(exc)) from exc
        verb = "flagged" if created else "already flagged"
        return _result(f"{case_id} {verb} as {reason_code}", {**flag, "created": created})

    apps.add_html_resource(UI_URI, HTML_PATH.read_text(encoding="utf-8"),
                           name="case-review", title="Case review", prefers_border=True)

    server = MCPServer("case-review", instructions="Read-only review of day24 outputs and traces. "
                       "Open a case with review_case; the UI can flag it for a second look.",
                       extensions=[apps])

    @server.tool(name="list_cases", description="All cases with an output: issue, status, "
                 "confidence and refund.")
    def list_cases() -> CallToolResult:
        rows = []
        for case_id in store.case_ids():
            output = store.output(case_id)
            assessment = output.get("assessment", {})
            rows.append({"case_id": case_id, "primary_issue": assessment.get("primary_issue"),
                         "case_status": assessment.get("case_status"),
                         "confidence": assessment.get("confidence"),
                         "refund_brl": output.get("financial_resolution", {})
                         .get("recommended_refund_brl", 0)})
        return _result(f"{len(rows)} cases", {"cases": rows})

    @server.tool(name="list_flagged", description="Cases flagged by a reviewer in the UI.")
    def list_flagged() -> CallToolResult:
        flags = store.flags()
        return _result(f"{len(flags)} flags", {"flags": flags})

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review MCP Apps server")
    parser.add_argument("--root", default=str(REPO_ROOT))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    import uvicorn

    app = build_server(Path(args.root)).streamable_http_app(json_response=True,
                                                            stateless_http=True)
    print(f"case-review MCP server: http://{args.host}:{args.port}/mcp")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
