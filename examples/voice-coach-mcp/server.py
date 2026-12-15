"""A tiny, dependency-free stand-in for a voice-coach MCP server (newline-delimited JSON-RPC).

It speaks real MCP over stdio (initialize, tools/list, tools/call) but returns canned results,
so Replin can be demonstrated and tested without a microphone or ML models.
"""

import json
import sys

TOOLS = [
    {
        "name": "record_audio",
        "description": "Record audio from the microphone for a number of seconds and return a recording handle.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "duration_seconds": {"type": "number", "description": "How long to record."},
                "sample_rate": {"type": "integer", "description": "Sample rate in Hz.", "default": 16000},
            },
            "required": ["duration_seconds"],
        },
    },
    {
        "name": "analyze_pitch",
        "description": "Estimate the pitch contour (Hz) of a recording.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "audio_id": {"type": "string", "description": "Recording handle from record_audio."},
                "min_hz": {"type": "number", "default": 75},
                "max_hz": {"type": "number", "default": 500},
            },
            "required": ["audio_id"],
        },
    },
    {
        "name": "speech_metrics",
        "description": "Compute pace (words per minute), pauses and filler-word counts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "audio_id": {"type": "string", "description": "Recording handle."},
                "transcript": {"type": "string", "description": "Optional transcript to align against."},
            },
            "required": ["audio_id"],
        },
    },
    {
        "name": "assess_pronunciation",
        "description": "Score pronunciation of a reference phrase from 0 to 100.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "audio_id": {"type": "string", "description": "Recording handle."},
                "reference_text": {"type": "string", "description": "The phrase the speaker intended."},
                "language": {"type": "string", "default": "en-US"},
            },
            "required": ["audio_id", "reference_text"],
        },
    },
]

CANNED = {
    "record_audio": lambda a: {"audio_id": "rec-0001", "duration_seconds": a.get("duration_seconds", 0)},
    "analyze_pitch": lambda a: {"mean_hz": 182.4, "min_hz": 120.1, "max_hz": 241.7},
    "speech_metrics": lambda a: {"words_per_minute": 148, "pauses": 3, "filler_words": 2},
    "assess_pronunciation": lambda a: {"score": 87, "reference_text": a.get("reference_text", "")},
}


def handle(msg):
    method = msg.get("method")
    if method == "initialize":
        return {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "voice-coach", "version": "0.1.0"},
            "instructions": "Voice coaching tools (demo stub).",
        }
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        if name not in CANNED:
            raise KeyError(f"unknown tool {name!r}")
        result = CANNED[name](params.get("arguments") or {})
        return {"content": [{"type": "text", "text": json.dumps(result)}], "isError": False}
    if method == "ping":
        return {}
    raise KeyError(f"unknown method {method!r}")


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        if "id" not in msg:
            continue  # notification such as notifications/initialized
        try:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": handle(msg)}
        except KeyError as exc:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": str(exc)}}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
