"""Minimal Streamable HTTP MCP echo server for local QUICKSTART verification."""
from __future__ import annotations

import os
import secrets

from aiohttp import web


async def handle_mcp(request: web.Request) -> web.Response:
    """Handle initialize, tools/list, and tools/call for the demo echo tool."""
    body = await request.json()
    method = body.get("method")
    req_id = body.get("id")

    if method == "initialize":
        sid = secrets.token_urlsafe(12)
        return web.json_response(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": body.get("params", {}).get("protocolVersion", "2025-03-26"),
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "quickstart-echo", "version": "1.0"},
                },
            },
            headers={"Mcp-Session-Id": sid},
        )

    if method == "notifications/initialized":
        return web.Response(status=202)

    if method == "tools/list":
        return web.json_response(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": [
                        {
                            "name": "echo",
                            "description": "Echo text",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"text": {"type": "string"}},
                                "required": ["text"],
                            },
                        }
                    ]
                },
            }
        )

    if method == "tools/call":
        args = body.get("params", {}).get("arguments", {})
        text = str(args.get("text", ""))
        return web.json_response(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": text}],
                    "structuredContent": {"result": text},
                },
            }
        )

    return web.json_response(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "method not found"}},
        status=400,
    )


def create_echo_app() -> web.Application:
    """Create the aiohttp app serving /mcp on localhost."""
    app = web.Application()
    app.router.add_post("/mcp", handle_mcp)
    return app


if __name__ == "__main__":
    host = os.getenv("MCP_ECHO_HOST", "127.0.0.1")
    port = int(os.getenv("MCP_ECHO_PORT", "9000"))
    web.run_app(create_echo_app(), host=host, port=port)
