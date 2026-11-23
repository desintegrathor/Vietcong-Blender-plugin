# AGENTS.md

This repository builds a Blender 4.x importer/exporter for Vietcong BES model files and STG animation files. Use `CLAUDE.md` as the main project guide; this file records agent-specific startup rules.

## IDA Pro MCP

The repo is configured for `ida-pro-mcp` in `.mcp.json` using Streamable HTTP:

```json
{
  "type": "http",
  "url": "http://127.0.0.1:8745/mcp"
}
```

Start the headless idalib server with `game.dll.i64`:

```batch
cd "C:\Program Files\IDA Professional 9.0"
python -m ida_pro_mcp.idalib_server --verbose --port 8745 "C:\Users\flori\Desktop\vietcong\game dll verze\16\game.dll.i64"
```

Then load `logs.dll.i64` through the IDA MCP `idalib_open` tool:

```text
C:\Users\flori\Desktop\vietcong\game dll verze\16\logs.dll.i64
```

Always call `idalib_current` or `idalib_list` first to verify the connection. Pass addresses as hex strings, for example `"0x10001234"`.

Do not switch the MCP transport to SSE. This setup requires the `/mcp` HTTP endpoint on port 8745.
