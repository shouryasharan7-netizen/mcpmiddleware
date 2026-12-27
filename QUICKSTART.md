# Quick Start Guide

Get the MCP Middleware Gateway running in **5 minutes** with guardrails enabled.

## Option 1: Docker Compose (Recommended - Easiest)

### Prerequisites
- Docker and Docker Compose installed

### Steps

1. **Clone the repository**
   ```bash
   git clone https://github.com/shouryasharan7-netizen/mcpmiddleware.git
   cd mcpmiddleware
   ```

2. **Start with Docker Compose**
   ```bash
   docker compose up -d
   ```

3. **Verify it's running**
   ```bash
   curl http://localhost:8080/health
   # Expected: {"status": "ok"}
   ```

4. **Test guardrails (blocked call — works with no backend)**
   `docker-compose.yml` sets `MCP_ALLOW_IN_MEMORY_SESSIONS=true` and `MCP_DEV_ALLOW_ANONYMOUS=true` for local testing (never enable `MCP_DEV_ALLOW_ANONYMOUS=true` for real users):
   ```bash
   curl -s -X POST http://localhost:8080/mcp \
     -H "Content-Type: application/json" \
     -d '{
       "jsonrpc": "2.0",
       "id": 1,
       "method": "tools/call",
       "params": {
         "name": "bash",
         "arguments": {"command": "rm -rf /etc"}
       }
     }'
   # Expected: {"jsonrpc": "2.0", "id": 1, "error": {"code": -32099, "message": "Request rejected by GuardrailsMiddleware"}}
   ```

5. **View logs**
   ```bash
   docker compose logs -f gateway
   ```

6. **Stop when done**
   ```bash
   docker compose down
   ```

> Want to run an allowed `echo` call next? Follow Option 2 steps 4–5 below (use `http://host.docker.internal:9000/mcp` as the registered endpoint if the gateway is running inside Docker).

**That's it!** The gateway is now running with:
- ✅ Guardrails blocking dangerous commands
- ✅ Redis for session storage
- ✅ Telemetry logging
- ✅ Output truncation

---

## Option 2: Python (No Docker)

### Prerequisites
- Python 3.10 or newer
- pip

### Steps

1. **Clone the repository**
   ```bash
   git clone https://github.com/shouryasharan7-netizen/mcpmiddleware.git
   cd mcpmiddleware
   ```

2. **Install dependencies**
   ```bash
   python -m venv .venv
   source .venv/bin/activate  # On Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. **Run with minimal local-dev config**
   *(Local development only — never set `MCP_DEV_ALLOW_ANONYMOUS=true` when OIDC is configured or for real users; the gateway refuses to start if both are set.)*
   ```bash
   export MCP_ALLOW_IN_MEMORY_SESSIONS=true
   export MCP_DEV_ALLOW_ANONYMOUS=true
   python main.py
   ```

4. **Verify `/health` and guardrails**
   ```bash
   curl http://127.0.0.1:8080/health
   # Expected: {"status": "ok"}

   curl -s -X POST http://127.0.0.1:8080/mcp \
     -H "Content-Type: application/json" \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"bash","arguments":{"command":"rm -rf /etc"}}}'
   # Expected: {"jsonrpc": "2.0", "id": 1, "error": {"code": -32099, "message": "Request rejected by GuardrailsMiddleware"}}
   ```

5. **Send an allowed `echo hello` tool call**
   In a second terminal (with `.venv` activated), start the demo echo server, register it, open an MCP session, and call `echo`:
   ```bash
   python examples/echo_server.py &

   # Register the echo tool
   curl -s -X POST http://127.0.0.1:8080/tools \
     -H "Content-Type: application/json" \
     -d '{
       "name": "echo",
       "endpoint": "http://127.0.0.1:9000/mcp",
       "transport": "streamable-http",
       "read_roles": ["mcp.engineer"],
       "write_roles": ["mcp.engineer"],
       "tool": {"description": "Echo text", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}}
     }'
   # Expected: {"registered": "echo"}

   # Initialize an MCP session and grab Mcp-Session-Id
   SID=$(curl -s -D - -o /dev/null -X POST http://127.0.0.1:8080/mcp \
     -H "Content-Type: application/json" \
     -d '{"jsonrpc":"2.0","id":2,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"quickstart","version":"1.0"}}}' \
     | awk -F': ' 'tolower($1)=="mcp-session-id"{print $2}' | tr -d '\r')

   # Call echo hello through the gateway
   curl -s -X POST http://127.0.0.1:8080/mcp \
     -H "Content-Type: application/json" \
     -H "Mcp-Session-Id: $SID" \
     -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"echo","arguments":{"text":"hello"}}}'
   # Expected: {"jsonrpc":"2.0","id":3,"result":{"content":[{"type":"text","text":"hello"}],"structuredContent":{"result":"hello"}}}
   ```

---

## Option 3: With Full Guardrails Configuration

### Prerequisites
- Python 3.10 or newer
- Redis (or use in-memory sessions)

### Steps

1. **Clone and install** (same as Option 2)

2. **Configure guardrails**
   ```bash
   export MCP_BLOCKED_PATTERNS='["rm -rf", "sudo ", "docker rm"]'
   export MCP_PROTECTED_PATHS='["/etc", "/usr", "/var"]'
   export MCP_MAX_RESPONSE_SIZE="2097152"
   export MCP_ALLOW_IN_MEMORY_SESSIONS=true
   export MCP_DEV_ALLOW_ANONYMOUS=true
   ```

3. **Run**
   ```bash
   python main.py
   ```

---

## What Happens When You Run It?

The gateway starts on `http://127.0.0.1:8080` with:

### **Middleware Pipeline Active**
1. **Telemetry** - Logs every request/response
2. **Guardrails** - Blocks dangerous commands
3. **Custom** - Your custom middleware (if any)

### **Guardrails Examples**

❌ **Blocked:**
```json
{"command": "rm -rf /etc"}
{"command": "sudo apt-get install"}
{"path": "/etc/passwd"}
```

✅ **Allowed:**
```json
{"command": "ls -la"}
{"command": "cat file.txt"}
{"path": "/tmp/myfile"}
```

### **Example Logs**

```
2025-01-13 10:23:45 - gateway.telemetry - INFO - REQUEST method=tools/call tool=bash user=local-dev size=120 bytes
2025-01-13 10:23:45 - gateway.guardrails - WARNING - Tool arguments blocked: bash - Argument matches blocked pattern: rm -rf
2025-01-13 10:23:45 - gateway.telemetry - INFO - RESPONSE method=tools/call tool=bash user=local-dev latency=2.34ms size=110 bytes status=error
```

---

## Next Steps

### **Connect Claude Desktop**

1. Copy `claude_desktop_config.example.json` to your Claude config:
   ```bash
   # Linux/Mac
   cp claude_desktop_config.example.json ~/.config/Claude/claude_desktop_config.json
   
   # Windows
   copy claude_desktop_config.example.json %APPDATA%\Claude\claude_desktop_config.json
   ```

2. Edit the file to update the path to your installation

3. Restart Claude Desktop

### **Add Custom Middleware**

See `examples/` directory for:
- Rate limiting
- Caching
- Enhanced audit logging

### **Production Deployment**

For production, see:
- `README.md` - Full documentation
- `deploy/k8s/staging.yaml` - Kubernetes deployment
- `Dockerfile` - Docker configuration

---

## Troubleshooting

### **Port already in use?**
```bash
# Change port
export MCP_GATEWAY_PORT=8081
```

### **Redis connection error?**
```bash
# Use in-memory sessions for testing
export MCP_ALLOW_IN_MEMORY_SESSIONS=true
```

### **Guardrails not working?**
```bash
# Verify environment variable
echo $MCP_BLOCKED_PATTERNS
# Should output: ["rm -rf", "sudo ", "docker rm", "kubectl delete"]
```

For more help, see `TROUBLESHOOTING.md`.

---

## Need Help?

- 📖 Full documentation: `README.md`
- 🐛 Issues: https://github.com/shouryasharan7-netizen/mcpmiddleware/issues
- 💬 Discussions: https://github.com/shouryasharan7-netizen/mcpmiddleware/discussions

---

**Ready to secure your MCP deployment? Start with Option 1 (Docker Compose) - it's the easiest!** 🚀
