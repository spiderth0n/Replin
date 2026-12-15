import asyncio
import json
import os
import sys

import pytest

from replin.bridge import (
    AppGroupBridge,
    StdioBridge,
    WebSocketBridge,
    bridge_for,
    build_invoke_url,
    parse_invoke_url,
)


def test_bridge_selection():
    assert bridge_for("android_shell") is WebSocketBridge
    assert bridge_for("ios_shell") is AppGroupBridge
    for t in ("claude_desktop", "generic_mcp"):
        assert bridge_for(t) is StdioBridge


def test_websocket_defaults():
    bridge = WebSocketBridge("python")
    assert bridge.host == "0.0.0.0" and bridge.port == 18765


def test_websocket_bridge_roundtrip(example_server):
    from websockets.asyncio.client import connect

    async def scenario() -> dict:
        bridge = WebSocketBridge(example_server[0], example_server[1:], host="127.0.0.1", port=0)
        await bridge.start()
        try:
            async with connect(f"ws://127.0.0.1:{bridge.port}") as ws:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
                return json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        finally:
            await bridge.stop()

    result = asyncio.run(scenario())
    assert len(result["result"]["tools"]) == 4


def test_stdio_bridge_passthrough(example_server, tmp_path, capfd):
    # StdioBridge inherits this process's stdio; run it in a subprocess to observe the passthrough.
    import subprocess

    code = (
        "from replin.bridge import StdioBridge; import sys; "
        "sys.exit(StdioBridge(sys.argv[1], sys.argv[2:]).run())"
    )
    req = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n"
    proc = subprocess.run(
        [sys.executable, "-c", code, *example_server],
        input=req,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert json.loads(proc.stdout)["id"] == 7


def test_invoke_url_roundtrip():
    url = build_invoke_url("analyze_pitch", {"audio_id": "rec 1", "min_hz": 80}, "abc")
    assert url.startswith("replin://invoke?tool=analyze_pitch&args=")
    assert parse_invoke_url(url) == {
        "tool": "analyze_pitch",
        "arguments": {"audio_id": "rec 1", "min_hz": 80},
        "id": "abc",
    }
    for bad in (
        "http://invoke?tool=x",
        "replin://other?tool=x",
        "replin://invoke?args=%7B%7D",
        "replin://invoke?tool=x&args=nope",
        "replin://invoke?tool=x&args=%5B%5D",
    ):
        with pytest.raises(ValueError):
            parse_invoke_url(bad)


def test_app_group_bridge(tmp_path):
    bridge = AppGroupBridge("group.test", container=tmp_path)
    path = bridge.handle_url(build_invoke_url("speech_metrics", {"audio_id": "r"}, "req-1"))
    msg = json.loads(path.read_text())
    assert msg["method"] == "tools/call" and msg["id"] == "req-1"
    assert msg["params"] == {"name": "speech_metrics", "arguments": {"audio_id": "r"}}

    (bridge.outbox / "00000001.json").write_text(json.dumps({"id": 1, "result": {}}))
    assert bridge.poll_responses() == [{"id": 1, "result": {}}]
    assert not list(bridge.outbox.glob("*.json"))
    if sys.platform != "darwin":
        assert bridge.notify("x") is False
    assert os.path.isdir(bridge.inbox)
