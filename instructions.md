# Instructions for New Claude Code or Codex Session

## Context

The IDA Pro MCP server should run on port 8745 with `game.dll.i64` loaded first. It is started with:

```batch
cd "C:\Program Files\IDA Professional 9.0"
python -m ida_pro_mcp.idalib_server --verbose --port 8745 "C:\Users\flori\Desktop\vietcong\game dll verze\16\game.dll.i64"
```

The MCP connection uses **Streamable HTTP** transport (`/mcp` endpoint), not SSE. This is configured in `.mcp.json` as:

```json
{
  "type": "http",
  "url": "http://127.0.0.1:8745/mcp"
}
```

Do not change it to SSE; SSE does not work with this ida-pro-mcp setup.

## What to Do Immediately

1. Verify the `mcp__ida-pro-mcp__` tools are available by calling `mcp__ida-pro-mcp__idalib_current` or `mcp__ida-pro-mcp__idalib_list`.
2. Load the additional IDA database using `mcp__ida-pro-mcp__idalib_open`:
   - `C:\Users\flori\Desktop\vietcong\game dll verze\16\logs.dll.i64`
3. Use `mcp__ida-pro-mcp__idalib_list` to confirm both `game.dll.i64` and `logs.dll.i64` are loaded.
4. Report back that static analysis is ready.

## If ida-pro-mcp Tools Are Not Available

Check if port 8745 is listening:

```batch
netstat -ano | findstr 8745
```

If it is listening but tools are unavailable, the server was probably started after Claude Code or Codex. Restart the agent session so MCP tools are discovered.

If it is not listening, start the server:

```batch
cd "C:\Program Files\IDA Professional 9.0"
python -m ida_pro_mcp.idalib_server --verbose --port 8745 "C:\Users\flori\Desktop\vietcong\game dll verze\16\game.dll.i64"
```
