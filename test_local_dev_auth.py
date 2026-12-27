"""Wide HTTP boundary tests for local dev anonymous mode and fail-closed auth guards."""
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main
from pipeline import reset_pipeline


class TestLocalDevAuthBypass(unittest.IsolatedAsyncioTestCase):
    """Verify anonymous quickstart access works locally while real deployments stay fail-closed."""

    async def asyncSetUp(self):
        reset_pipeline()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "gateway.sqlite3")
        self.audit_path = os.path.join(self.tmpdir.name, "audit.jsonl")
        self.db_patch = patch.object(main, "DB_PATH", self.db_path)
        self.audit_patch = patch.object(main, "AUDIT_PATH", self.audit_path)
        self.db_patch.start()
        self.audit_patch.start()
        self.clients = []
        self.servers = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        for server in self.servers:
            await server.close()
        self.audit_patch.stop()
        self.db_patch.stop()
        self.tmpdir.cleanup()
        reset_pipeline()

    async def _start_gateway(self, env_overrides):
        clear_oidc = {
            "MCP_OIDC_ISSUER": "",
            "MCP_OIDC_AUDIENCE": "",
            "MCP_OIDC_JWKS_URI": "",
            "MCP_DEV_ALLOW_ANONYMOUS": "",
            "MCP_ALLOW_IN_MEMORY_SESSIONS": "",
            "MCP_REDIS_URL": "",
        }
        clear_oidc.update(env_overrides)
        with patch.dict(os.environ, clear_oidc, clear=False):
            for key in ("MCP_OIDC_ISSUER", "MCP_OIDC_AUDIENCE", "MCP_OIDC_JWKS_URI", "MCP_REDIS_URL"):
                if clear_oidc[key] == "":
                    os.environ.pop(key, None)
            client = TestClient(TestServer(main.create_app()))
            try:
                await client.start_server()
            except Exception:
                await client.close()
                raise
            self.clients.append(client)
            return client

    async def test_real_oidc_and_in_memory_sessions_only_still_refuse_missing_token(self):
        """MCP_ALLOW_IN_MEMORY_SESSIONS alone or with OIDC configured must still return 401 without a token."""
        for label, env in (
            (
                "oidc_configured",
                {
                    "MCP_OIDC_ISSUER": "https://issuer.test/",
                    "MCP_OIDC_AUDIENCE": "mcp-gateway",
                    "MCP_OIDC_JWKS_URI": "https://issuer.test/jwks",
                    "MCP_ALLOW_IN_MEMORY_SESSIONS": "true",
                },
            ),
            (
                "in_memory_sessions_only",
                {
                    "MCP_ALLOW_IN_MEMORY_SESSIONS": "true",
                },
            ),
        ):
            with self.subTest(mode=label):
                reset_pipeline()
                client = await self._start_gateway(env)
                with patch.dict(os.environ, env, clear=False):
                    resp = await client.post(
                        "/mcp",
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "tools/call",
                            "params": {"name": "bash", "arguments": {"command": "rm -rf /etc"}},
                        },
                    )
                    self.assertEqual(resp.status, 401)
                    self.assertIn("bearer token required", await resp.text())

                    tools_resp = await client.get("/tools")
                    self.assertEqual(tools_resp.status, 401)

    async def test_dev_anonymous_refuses_startup_when_oidc_configured_or_no_in_memory_sessions(self):
        """Startup fails closed if MCP_DEV_ALLOW_ANONYMOUS=true conflicts with OIDC or lacks dev session flag."""
        bad_configs = [
            {
                "MCP_DEV_ALLOW_ANONYMOUS": "true",
                "MCP_ALLOW_IN_MEMORY_SESSIONS": "true",
                "MCP_OIDC_ISSUER": "https://issuer.test/",
            },
            {
                "MCP_DEV_ALLOW_ANONYMOUS": "true",
                "MCP_ALLOW_IN_MEMORY_SESSIONS": "true",
                "MCP_OIDC_JWKS_URI": "https://issuer.test/jwks",
            },
            {
                "MCP_DEV_ALLOW_ANONYMOUS": "true",
                "MCP_ALLOW_IN_MEMORY_SESSIONS": "false",
            },
        ]
        for env in bad_configs:
            with self.subTest(env=env):
                reset_pipeline()
                with self.assertRaises(RuntimeError):
                    await self._start_gateway(env)

    async def test_dev_anonymous_answers_guardrails_block_and_allowed_echo_without_token(self):
        """With MCP_DEV_ALLOW_ANONYMOUS=true, quickstart calls work without a token while bad tokens still fail."""
        async def fake_echo_backend(request):
            body = await request.json()
            method = body.get("method")
            if method == "initialize":
                return web.json_response(
                    {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "result": {"protocolVersion": "2025-03-26", "capabilities": {}},
                    },
                    headers={"Mcp-Session-Id": "echo-sid-1"},
                )
            if method == "tools/call":
                text = body["params"]["arguments"]["text"]
                return web.json_response(
                    {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "result": {
                            "content": [{"type": "text", "text": text}],
                            "structuredContent": {"result": text},
                        },
                    }
                )
            return web.json_response({"jsonrpc": "2.0", "id": body.get("id"), "result": {}})

        backend_app = web.Application()
        backend_app.router.add_post("/mcp", fake_echo_backend)
        backend_server = TestServer(backend_app)
        await backend_server.start_server()
        self.servers.append(backend_server)
        backend_url = str(backend_server.make_url("/mcp"))

        dev_env = {
            "MCP_DEV_ALLOW_ANONYMOUS": "true",
            "MCP_ALLOW_IN_MEMORY_SESSIONS": "true",
        }
        client = await self._start_gateway(dev_env)

        with patch.dict(os.environ, dev_env, clear=False):
            for key in ("MCP_OIDC_ISSUER", "MCP_OIDC_AUDIENCE", "MCP_OIDC_JWKS_URI"):
                os.environ.pop(key, None)

            # 1. Blocked call from QUICKSTART.md gets JSON-RPC rejection from GuardrailsMiddleware.
            blocked_resp = await client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "bash", "arguments": {"command": "rm -rf /etc"}},
                },
            )
            self.assertEqual(blocked_resp.status, 200)
            blocked_body = await blocked_resp.json()
            self.assertEqual(blocked_body["error"]["code"], -32099)
            self.assertIn("GuardrailsMiddleware", blocked_body["error"]["message"])

            # 2. Allowed call: register echo, initialize session, and call echo hello without a token.
            reg_resp = await client.post(
                "/tools",
                json={
                    "name": "echo",
                    "endpoint": backend_url,
                    "transport": "streamable-http",
                    "read_roles": ["mcp.engineer"],
                    "write_roles": ["mcp.engineer"],
                    "tool": {"description": "Echo text", "inputSchema": {"type": "object"}},
                },
            )
            self.assertEqual(reg_resp.status, 201)

            init_resp = await client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "quickstart", "version": "1.0"},
                    },
                },
            )
            self.assertEqual(init_resp.status, 200)
            sid = init_resp.headers.get("Mcp-Session-Id")
            self.assertTrue(sid)

            echo_resp = await client.post(
                "/mcp",
                headers={"Mcp-Session-Id": sid},
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "echo", "arguments": {"text": "hello"}},
                },
            )
            self.assertEqual(echo_resp.status, 200)
            echo_body = await echo_resp.json()
            self.assertEqual(echo_body["result"]["structuredContent"], {"result": "hello"})

            # 3. Explicitly supplying a bearer token must still be refused (503 OIDC unconfigured; no silent fallback).
            bad_auth_resp = await client.post(
                "/mcp",
                headers={"Authorization": "Bearer not-a-valid-jwt"},
                json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
            )
            self.assertEqual(bad_auth_resp.status, 503)


if __name__ == "__main__":
    unittest.main()
