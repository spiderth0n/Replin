# voice-coach-mcp demo

A "voice-coach" MCP server in miniature, with four tools:

| Tool | What it does |
| --- | --- |
| record_audio | Record from the microphone and return a recording handle |
| analyze_pitch | Estimate the pitch contour of a recording |
| speech_metrics | Words per minute, pauses, filler words |
| assess_pronunciation | Score pronunciation against a reference phrase |

Files:

- sample-manifest.json - static manifest (what Replin consumes)
- server.py - dependency-free stdio MCP stub with canned answers, so the live handshake works

## Try it

From the repository root:

```bash
make demo                          # android_shell, ios_shell, claude_desktop, generic_mcp (+ grok)

# live handshake against the stub
.venv/bin/replin inspect "python3 examples/voice-coach-mcp/server.py"

# let Replin detect this machine, resolve the example dir, and package it
.venv/bin/replin convert examples/voice-coach-mcp --target auto --out demo-out/auto

# one target, static manifest
.venv/bin/replin convert examples/voice-coach-mcp/sample-manifest.json --target generic_mcp --out demo-out

# one target with a runnable payload (vendors server.py; no network needed)
.venv/bin/replin build examples/voice-coach-mcp/sample-manifest.json ios_shell \
    --project examples/voice-coach-mcp --out demo-out/with-payload
```

Output lands in `demo-out/voice-coach/<target>/`:

- android_shell/ - plugin.json, McpForegroundService.kt, AndroidManifest.snippet.xml, INTEGRATION.md
- ios_shell/ - plugin.json, McpBridgeExtension.swift, Info.plist.snippet.xml, INTEGRATION.md
- claude_desktop/ - claude_desktop_config.json, tools.json
- generic_mcp/ - mcp.json, tools.json
- grok/ - grok-plugin.json
