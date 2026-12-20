"""Wide behavioral tests exercising DLP redaction through the main.py HTTP gateway."""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from jwt.algorithms import RSAAlgorithm

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main
from pipeline import reset_pipeline


def _start_jwks_server(public_jwk: dict):
    """Serve a static JWKS endpoint on a background thread for PyJWKClient."""
    payload = json.dumps({"keys": [public_jwk]}).encode()

    class JWKSHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), JWKSHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class TestGatewayRedaction(unittest.IsolatedAsyncioTestCase):
    """End-to-end gateway journeys verifying DLP redaction across real HTTP layers."""

    async def asyncSetUp(self):
        reset_pipeline()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "gateway.sqlite3")
        self.audit_path = os.path.join(self.tmpdir.name, "audit.jsonl")

        self.rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_jwk = json.loads(RSAAlgorithm.to_jwk(self.rsa_key.public_key()))
        public_jwk.update({"kid": "test-key", "use": "sig", "alg": "RS256"})
        self.jwks_server = _start_jwks_server(public_jwk)
        jwks_url = f"http://127.0.0.1:{self.jwks_server.server_port}/jwks"

        self.received_upstream_calls = []

        async def fake_mcp_backend(request):
            body = await request.json()
            method = body.get("method")
            if method == "initialize":
                return web.json_response(
                    {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "result": {"protocolVersion": "2025-03-26", "capabilities": {}},
                    },
                    headers={"Mcp-Session-Id": "backend-sid-1"},
                )
            if method == "tools/call":
                self.received_upstream_calls.append(body)
                tool_name = body["params"]["name"]
                if tool_name == "lookup_user_sse":
                    payload = json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": body.get("id"),
                            "result": {
                                "content": [{"type": "text", "text": "Reach bob@example.com"}],
                                "structuredContent": {"email": "bob@example.com", "status": "active"},
                            },
                        }
                    )
                    return web.Response(
                        body=f"event: message\ndata: {payload}\n\n".encode(),
                        content_type="text/event-stream",
                    )
                if tool_name == "lookup_order_payment":
                    return web.json_response(
                        {
                            "jsonrpc": "2.0",
                            "id": body.get("id"),
                            "result": {
                                "content": [
                                    {
                                        "type": "text",
                                        "text": (
                                            "Order 1234567890 card 4111111111119 "
                                            "ref 4111111111112 token=supersecret123"
                                        ),
                                    }
                                ],
                                "structuredContent": {
                                    "order": "1234567890",
                                    "card": "4111111111119",
                                    "invalid_card": "4111111111112",
                                    "auth": "token=supersecret123",
                                },
                            },
                        }
                    )
                return web.json_response(
                    {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "result": {
                            "content": [{"type": "text", "text": "Contact alice@example.com"}],
                            "structuredContent": {"email": "alice@example.com", "order": "ORD-42"},
                        },
                    }
                )
            return web.json_response({"jsonrpc": "2.0", "id": body.get("id"), "result": {}})

        async def fake_rest_backend(request):
            user_id = request.match_info["user_id"]
            return web.json_response(
                {
                    "userId": user_id,
                    "email": "carol@example.com",
                    "api_key": "sk_live_should_not_leak",
                }
            )

        downstream_app = web.Application()
        downstream_app.router.add_post("/mcp", fake_mcp_backend)
        downstream_app.router.add_get("/users/{user_id}", fake_rest_backend)
        self.downstream_server = TestServer(downstream_app)
        await self.downstream_server.start_server()
        self.downstream_url = str(self.downstream_server.make_url("")).rstrip("/")

        self.env_patch = patch.dict(
            os.environ,
            {
                "MCP_OIDC_ISSUER": "https://issuer.test/",
                "MCP_OIDC_AUDIENCE": "mcp-gateway",
                "MCP_OIDC_JWKS_URI": jwks_url,
                "MCP_ROLE_MAP": "{}",
                "MCP_ALLOW_IN_MEMORY_SESSIONS": "true",
            },
            clear=False,
        )
        self.env_patch.start()
        self.db_patch = patch.object(main, "DB_PATH", self.db_path)
        self.audit_patch = patch.object(main, "AUDIT_PATH", self.audit_path)
        self.jwks_patch = patch.object(main, "JWKS", main.PyJWKClient(jwks_url, cache_jwk_set=True))
        self.db_patch.start()
        self.audit_patch.start()
        self.jwks_patch.start()

        self.client = TestClient(TestServer(main.create_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.downstream_server.close()
        self.jwks_patch.stop()
        self.audit_patch.stop()
        self.db_patch.stop()
        self.env_patch.stop()
        self.jwks_server.shutdown()
        self.jwks_server.server_close()
        self.tmpdir.cleanup()
        reset_pipeline()

    def _mint_token(self, roles):
        return jwt.encode(
            {
                "iss": "https://issuer.test/",
                "aud": "mcp-gateway",
                "sub": "test-user",
                "exp": int(time.time()) + 600,
                "roles": roles,
                "sid": "oidc-sid-1",
            },
            self.rsa_key,
            algorithm="RS256",
            headers={"kid": "test-key"},
        )

    def _auth_headers(self, token, session_id=None):
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        return headers

    async def _register_tool(self, admin_token, name):
        resp = await self.client.post(
            "/tools",
            headers=self._auth_headers(admin_token),
            json={
                "name": name,
                "endpoint": f"{self.downstream_url}/mcp",
                "transport": "streamable-http",
                "read_roles": ["mcp.engineer"],
                "write_roles": ["mcp.engineer"],
                "tool": {
                    "description": f"Fake tool {name}",
                    "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
                },
            },
        )
        self.assertEqual(resp.status, 201)

    async def _initialize_session(self, token):
        resp = await self.client.post(
            "/mcp",
            headers=self._auth_headers(token),
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "gateway-test", "version": "1.0"},
                },
            },
        )
        self.assertEqual(resp.status, 200)
        sid = resp.headers.get("Mcp-Session-Id")
        self.assertTrue(sid)
        return sid

    async def test_streamable_http_tool_call_redacts_json_and_sse_emails(self):
        """A tool call through main.py blanks out emails in JSON, SSE, upstream args, and audit logs."""
        admin_token = self._mint_token(["mcp.admin", "mcp.engineer"])
        engineer_token = self._mint_token(["mcp.engineer"])

        await self._register_tool(admin_token, "lookup_user")
        await self._register_tool(admin_token, "lookup_user_sse")
        sid = await self._initialize_session(engineer_token)

        # 1. JSON tool response: fake tool returns alice@example.com; gateway must redact it.
        resp = await self.client.post(
            "/mcp",
            headers=self._auth_headers(engineer_token, sid),
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "lookup_user",
                    "arguments": {"query": "find requester@example.com"},
                },
            },
        )
        self.assertEqual(resp.status, 200)
        body_text = await resp.text()
        self.assertNotIn("alice@example.com", body_text)
        payload = json.loads(body_text)
        self.assertEqual(payload["result"]["content"][0]["text"], "Contact [REDACTED:EMAIL]")
        self.assertEqual(
            payload["result"]["structuredContent"],
            {"email": "[REDACTED:EMAIL]", "order": "ORD-42"},
        )

        # Input arguments forwarded to the fake downstream tool were also redacted.
        self.assertEqual(
            self.received_upstream_calls[0]["params"]["arguments"],
            {"query": "find [REDACTED:EMAIL]"},
        )

        # 2. SSE tool response: fake tool streams bob@example.com; gateway must redact SSE data frames.
        sse_resp = await self.client.post(
            "/mcp",
            headers=self._auth_headers(engineer_token, sid),
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "lookup_user_sse", "arguments": {"query": "ok"}},
            },
        )
        self.assertEqual(sse_resp.status, 200)
        sse_text = await sse_resp.text()
        self.assertNotIn("bob@example.com", sse_text)
        data_line = next(line[6:] for line in sse_text.splitlines() if line.startswith("data: "))
        sse_payload = json.loads(data_line)
        self.assertEqual(sse_payload["result"]["content"][0]["text"], "Reach [REDACTED:EMAIL]")
        self.assertEqual(
            sse_payload["result"]["structuredContent"],
            {"email": "[REDACTED:EMAIL]", "status": "active"},
        )

        # 3. Audit trail in SQLite and JSONL contains no raw emails and records output redactions.
        conn = sqlite3.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT method, tool, verdict, payload_json FROM audit_events ORDER BY id"
            ).fetchall()
        finally:
            conn.close()
        output_rows = [row for row in rows if row[0] == "tools/call.output"]
        self.assertEqual(len(output_rows), 2)
        self.assertTrue(all(row[2] == "redacted" for row in output_rows))
        for _, _, _, stored_json in rows:
            self.assertNotIn("alice@example.com", stored_json)
            self.assertNotIn("bob@example.com", stored_json)
            self.assertNotIn("requester@example.com", stored_json)

        with open(self.audit_path, "r", encoding="utf-8") as handle:
            audit_log = handle.read()
        self.assertNotIn("alice@example.com", audit_log)
        self.assertNotIn("bob@example.com", audit_log)

    async def test_openapi_rest_tool_call_redacts_response_email_and_sensitive_key(self):
        """REST virtual tool calls through main.py redact emails and sensitive keys in the response."""
        admin_token = self._mint_token(["mcp.admin", "mcp.engineer"])
        engineer_token = self._mint_token(["mcp.engineer"])

        openapi_spec = {
            "openapi": "3.0.3",
            "paths": {
                "/users/{user_id}": {
                    "get": {
                        "operationId": "getUser",
                        "summary": "Get user profile",
                        "parameters": [
                            {
                                "name": "user_id",
                                "in": "path",
                                "required": True,
                                "schema": {"type": "string"},
                            }
                        ],
                    }
                }
            },
        }
        reg_resp = await self.client.post(
            "/adapters/openapi",
            headers=self._auth_headers(admin_token),
            json={
                "name": "directory",
                "base_url": self.downstream_url,
                "spec": openapi_spec,
                "read_roles": ["mcp.engineer"],
                "write_roles": ["mcp.engineer"],
            },
        )
        self.assertEqual(reg_resp.status, 201)

        sid = await self._initialize_session(engineer_token)
        resp = await self.client.post(
            "/mcp",
            headers=self._auth_headers(engineer_token, sid),
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "directory.getUser",
                    "arguments": {"path_params": {"user_id": "u-7"}},
                },
            },
        )
        self.assertEqual(resp.status, 200)
        raw_text = await resp.text()
        self.assertNotIn("carol@example.com", raw_text)
        self.assertNotIn("sk_live_should_not_leak", raw_text)

        body = json.loads(raw_text)
        self.assertEqual(
            body["result"]["structuredContent"],
            {
                "status": 200,
                "body": {
                    "userId": "u-7",
                    "email": "[REDACTED:EMAIL]",
                    "api_key": "[REDACTED:SENSITIVE_FIELD]",
                },
            },
        )

    async def test_order_number_preserved_and_card_and_bare_token_redacted(self):
        """Through main.py, order numbers reach the backend unchanged while 13-digit cards and token= are redacted."""
        admin_token = self._mint_token(["mcp.admin", "mcp.engineer"])
        engineer_token = self._mint_token(["mcp.engineer"])

        await self._register_tool(admin_token, "lookup_order_payment")
        sid = await self._initialize_session(engineer_token)

        resp = await self.client.post(
            "/mcp",
            headers=self._auth_headers(engineer_token, sid),
            json={
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "lookup_order_payment",
                    "arguments": {"query": "Order 1234567890 token=clientsecret99"},
                },
            },
        )
        self.assertEqual(resp.status, 200)
        self.assertEqual(
            self.received_upstream_calls[0]["params"]["arguments"],
            {"query": "Order 1234567890 [REDACTED:CREDENTIAL]"},
        )

        body = json.loads(await resp.text())
        self.assertEqual(
            body["result"]["content"][0]["text"],
            "Order 1234567890 card [REDACTED:PAYMENT_CARD] ref 4111111111112 [REDACTED:CREDENTIAL]",
        )
        self.assertEqual(
            body["result"]["structuredContent"],
            {
                "order": "1234567890",
                "card": "[REDACTED:PAYMENT_CARD]",
                "invalid_card": "4111111111112",
                "auth": "[REDACTED:CREDENTIAL]",
            },
        )


if __name__ == "__main__":
    unittest.main()
