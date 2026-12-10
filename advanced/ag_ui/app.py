"""AG-UI web app: ``POST /agent`` streams SSE, ``GET /`` serves the two-pane UI.

Run (mock gateway must be up, ``.env`` holds MCP_ENDPOINT / MCP_API_KEY):
    day24 mock-server --fault-rate 0.05
    python -m advanced.ag_ui.app            # http://127.0.0.1:8004
"""

from __future__ import annotations

import argparse
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway

from .agent import CASE_ID_PATTERN, AgentRuntime

REPO_ROOT = Path(__file__).resolve().parents[2]
PAGE = Path(__file__).with_name("index.html")
TRACE_FILE = Path("traces") / "agui-trace.jsonl"  # demo trace, never the submitted trace.jsonl


def make_runtime(root: Path) -> AgentRuntime:
    settings = Settings.load(root)
    contracts = Contracts(root / "contracts" / "schemas")

    def open_source() -> Any:
        return connect_gateway(settings.mcp_endpoint, settings.team_api_key, contracts)

    def load_case(case_id: str) -> dict[str, Any]:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ValueError(f"invalid case_id {case_id!r}")
        path = root / "inputs" / f"{case_id}.json"
        if not path.is_file():
            raise LookupError(f"unknown case {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    return AgentRuntime(contracts=contracts, trace_path=root / TRACE_FILE,
                        open_source=open_source, load_case=load_case)


def build_app(runtime: AgentRuntime, root: Path = REPO_ROOT) -> Starlette:
    async def page(_: Request) -> FileResponse:
        return FileResponse(PAGE)

    async def cases(_: Request) -> JSONResponse:
        manifest = json.loads((root / "case-set.json").read_text(encoding="utf-8"))
        return JSONResponse({"case_ids": manifest["case_ids"]})

    async def agent(request: Request) -> Response:
        try:
            run = RunAgentInput.model_validate(await request.json())
        except (ValidationError, ValueError) as exc:
            return JSONResponse({"error": f"invalid RunAgentInput: {exc}"[:500]}, status_code=422)
        encoder = EventEncoder(accept=request.headers.get("accept"))

        async def stream() -> AsyncIterator[str]:
            async for event in runtime.run(run):
                yield encoder.encode(event)

        return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                                 headers={"Cache-Control": "no-cache"})

    return Starlette(routes=[Route("/", page), Route("/api/cases", cases),
                             Route("/agent", agent, methods=["POST"])])


def main() -> None:
    parser = argparse.ArgumentParser(description="AG-UI demo for solve_case")
    parser.add_argument("--root", default=str(REPO_ROOT))
    parser.add_argument("--port", type=int, default=8004)
    args = parser.parse_args()
    import uvicorn

    root = Path(args.root).resolve()
    print(f"AG-UI app: http://127.0.0.1:{args.port}")
    uvicorn.run(build_app(make_runtime(root), root), host="127.0.0.1", port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
