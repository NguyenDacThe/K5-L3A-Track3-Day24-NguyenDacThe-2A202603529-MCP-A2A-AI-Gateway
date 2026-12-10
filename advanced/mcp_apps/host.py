"""Minimal local MCP Apps host for the review interface."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from .server import build_server


def create_app(root: Path, flags_path: Path | None = None) -> Starlette:
    server = build_server(root, flags_path)

    async def index(request: Request) -> FileResponse:
        return FileResponse(Path(__file__).with_name("host.html"))

    async def resource(request: Request) -> Response:
        async with Client(server) as client:
            tools = await client.list_tools()
            review = next(tool for tool in tools.tools if tool.name == "review_case")
            result = await client.read_resource(review.meta["ui"]["resourceUri"])
        return Response(result.contents[0].text, media_type="text/html;profile=mcp-app")

    async def call(request: Request) -> JSONResponse:
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            return JSONResponse({"error": "Origin not allowed"}, status_code=403)
        name = request.path_params["name"]
        if name not in {"list_cases", "review_case", "flag_case"}:
            return JSONResponse({"error": "Unknown tool"}, status_code=404)
        try:
            arguments = await request.json()
        except ValueError:
            return JSONResponse({"error": "Arguments must be JSON"}, status_code=400)
        if not isinstance(arguments, dict):
            return JSONResponse({"error": "Arguments must be an object"}, status_code=400)
        async with Client(server) as client:
            result = await client.call_tool(name, arguments)
        return JSONResponse(result.model_dump(mode="json", by_alias=True, exclude_none=True))

    return Starlette(routes=[
        Route("/", index),
        Route("/resource", resource),
        Route("/api/tools/{name}", call, methods=["POST"]),
    ])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local MCP Apps review host")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--flags-path", type=Path)
    parser.add_argument("--port", type=int, default=8101)
    args = parser.parse_args()
    uvicorn.run(create_app(args.root, args.flags_path), host="127.0.0.1", port=args.port)
