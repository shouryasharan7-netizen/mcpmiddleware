"""End-to-end test verifying examples/echo_server.py works behind the main.py gateway."""
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main
from examples.echo_server import create_echo_app
from pipeline import reset_pipeline


class TestQuickstartEchoServer(unittest.IsolatedAsyncioTestCase):
    """Verify the QUICKSTART echo demo server answers calls through the gateway."""

    async def asyncSetUp(self):
        reset_pipeline()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(main, "DB_PATH", os.path.join(self.tmpdir.name, "gateway.sqlite3"))
        self.audit_patch = patch.object(main, "AUDIT_PATH", os.path.join(self.tmpdir.name, "audit.jsonl"))
        self.db_patch.start()
        self.audit_patch.start()

        self.echo_server = TestServer(create_echo_app())
        await self.echo_server.start_server()
        self.echo_url = str(self.echo_server.make_url("/mcp"))

        self.env_patch = patch.dict(
            os.environ,
            {
                "MCP_DEV_ALLOW_ANONYMOUS": "true",
                "MCP_ALLOW_IN_MEMORY_SESSIONS": "true",
            },
            clear=False,
        )
        self.env_patch.start()
        for key in ("MCP_OIDC_ISSUER", "MCP_OIDC_AUDIENCE", "MCP_OIDC_JWKS_URI"):
            os.environ.pop(key, None)

        self.client = TestClient(TestServer(main.create_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.echo_server.close()
        self.env_patch.stop()
        self.audit_patch.stop()
        self.db_patch.stop()
        self.tmpdir.cleanup()
        reset_pipeline()

    async def test_quickstart_echo_server_answers_hello(self):
        reg = await self.client.post(
            "/tools",
            json={
                "name": "echo",
                "endpoint": self.echo_url,
                "transport": "streamable-http",
                "read_roles": ["mcp.engineer"],
                "write_roles": ["mcp.engineer"],
                "tool": {"description": "Echo text", "inputSchema": {"type": "object"}},
            },
        )
        self.assertEqual(reg.status, 201)

        init = await self.client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "qs", "version": "1"}},
            },
        )
        self.assertEqual(init.status, 200)
        sid = init.headers["Mcp-Session-Id"]

        call = await self.client.post(
            "/mcp",
            headers={"Mcp-Session-Id": sid},
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "echo", "arguments": {"text": "hello"}}},
        )
        self.assertEqual(call.status, 200)
        body = await call.json()
        self.assertEqual(body["result"]["structuredContent"], {"result": "hello"})


if __name__ == "__main__":
    unittest.main()
