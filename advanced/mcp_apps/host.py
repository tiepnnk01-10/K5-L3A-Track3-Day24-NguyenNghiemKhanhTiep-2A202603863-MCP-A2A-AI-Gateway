"""Minimal MCP Apps host for the demo: renders ``ui://`` resources in a sandboxed iframe.

The browser page (``host.html``) implements the host side of the MCP Apps postMessage protocol;
this backend relays its MCP requests to the case-review server through an in-process
``mcp.Client``. Run:  ``python -m advanced.mcp_apps.host``  then open http://127.0.0.1:8003
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from .server import REPO_ROOT, build_server

HOST_PAGE = Path(__file__).with_name("host.html")


def _dump(model: Any) -> dict[str, Any]:
    return model.model_dump(by_alias=True, mode="json", exclude_none=True)


def build_app(root: Path = REPO_ROOT) -> Starlette:
    server = build_server(root)

    async def page(_: Request) -> FileResponse:
        return FileResponse(HOST_PAGE)

    async def tools(_: Request) -> JSONResponse:
        async with Client(server) as client:
            listed = (await client.list_tools()).tools
        return JSONResponse({"tools": [_dump(tool) for tool in listed]})

    async def call(request: Request) -> JSONResponse:
        body = await request.json()
        name, arguments = body.get("name"), body.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return JSONResponse({"error": "name and arguments are required"}, status_code=400)
        async with Client(server) as client:
            result = await client.call_tool(name, arguments)
        return JSONResponse(_dump(result))

    async def resource(request: Request) -> JSONResponse:
        uri = request.query_params.get("uri", "")
        if not uri.startswith("ui://"):
            return JSONResponse({"error": "only ui:// resources"}, status_code=400)
        async with Client(server) as client:
            content = (await client.read_resource(uri)).contents[0]
        return JSONResponse(_dump(content))

    return Starlette(routes=[Route("/", page), Route("/api/tools", tools),
                             Route("/api/call", call, methods=["POST"]),
                             Route("/api/resource", resource)])


def main() -> None:
    parser = argparse.ArgumentParser(description="mini MCP Apps host for case-review")
    parser.add_argument("--root", default=str(REPO_ROOT))
    parser.add_argument("--port", type=int, default=8003)
    args = parser.parse_args()
    import uvicorn

    print(f"MCP Apps host: http://127.0.0.1:{args.port}")
    uvicorn.run(build_app(Path(args.root)), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
