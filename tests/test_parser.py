import json
import sys
import time
from pathlib import Path

import pytest

from replin import __version__
from replin.models import ServerManifest, Tool, ToolParameter
from replin.parser import ManifestError, ManifestParser
from replin.sandbox import PROFILES, profile_for
from replin.targets import TARGETS, normalize_target

SILENT = str(Path(__file__).with_name("silent_server.py"))


def make_manifest() -> ServerManifest:
    return ServerManifest(
        name="demo",
        version="1.2.3",
        description="d",
        command="python",
        args=["-m", "demo"],
        env={"A": "b"},
        tools=[
            Tool(
                name="t",
                description="tool",
                parameters=[ToolParameter(name="x", type="integer", required=True)],
            )
        ],
        permissions=["microphone"],
        models=["m"],
        size_mb=1.5,
    )


def test_version():
    assert __version__ == "0.1.0"


def test_manifest_roundtrip(tmp_path):
    manifest = make_manifest()
    path = tmp_path / "m.json"
    path.write_text(manifest.model_dump_json(indent=2))
    loaded = ManifestParser.from_file(path)
    assert loaded == manifest
    assert loaded.tool_count == 1
    assert loaded.tools[0].json_schema()["required"] == ["x"]


def test_sample_manifest_loads(sample_path):
    manifest = ManifestParser.from_file(sample_path)
    assert [t.name for t in manifest.tools] == [
        "record_audio",
        "analyze_pitch",
        "speech_metrics",
        "assess_pronunciation",
    ]


def test_from_file_errors(tmp_path):
    with pytest.raises(ManifestError):
        ManifestParser.from_file(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(ManifestError):
        ManifestParser.from_file(bad)


def test_mcp_tool_shape_accepted():
    tool = Tool.model_validate(
        {
            "name": "a",
            "inputSchema": {
                "type": "object",
                "properties": {"q": {"type": "string"}},
                "required": ["q"],
            },
        }
    )
    assert tool.parameters[0].name == "q" and tool.parameters[0].required


def test_sandbox_profile_selection():
    android = profile_for("android_shell")
    assert android.mode == "foreground_service"
    assert "android.permission.RECORD_AUDIO" in android.permissions
    assert "android.permission.FOREGROUND_SERVICE" in android.permissions
    assert android.foreground_notification["channel_id"] == "replin_mcp_service"
    assert android.foreground_notification["text"]
    assert profile_for("android") is android

    ios = profile_for("ios_shell")
    assert ios.mode == "app_extension_plus_daemon"
    assert ios.cpu_limit_seconds == 30
    assert "audio" in ios.background_modes
    assert ios.suspension["background_cpu_seconds"] == 30
    assert ios.suspension["on_resume"]

    for t in ("claude_desktop", "generic_mcp", "grok", "desktop"):
        assert profile_for(t).mode == "native_stdio"
    assert set(PROFILES) == {"android", "ios", "desktop"}
    with pytest.raises(ValueError):
        profile_for("toaster")


def test_normalize_target():
    assert normalize_target("android") == "android_shell"
    assert normalize_target("ios") == "ios_shell"
    assert set(TARGETS) >= {"android_shell", "ios_shell", "claude_desktop", "generic_mcp"}
    with pytest.raises(ValueError):
        normalize_target("nope")


def test_convert_tools_per_target(sample_path):
    manifest = ManifestParser.from_file(sample_path)
    claude = ManifestParser.convert_tools(manifest, "claude_desktop")
    assert claude[0]["inputSchema"]["required"] == ["duration_seconds"]
    generic = ManifestParser.convert_tools(manifest, "generic_mcp")
    assert generic == claude
    grok = ManifestParser.convert_tools(manifest, "grok")
    assert "input_schema" in grok[0]
    android = ManifestParser.convert_tools(manifest, "android")
    assert android[0]["invoke"]["url"] == "ws://127.0.0.1:18765"
    ios = ManifestParser.convert_tools(manifest, "ios")
    assert ios[1]["invoke"]["url_template"].startswith("replin://invoke?tool=analyze_pitch")


def test_from_live_handshake(example_server):
    manifest = ManifestParser.from_live(example_server[0], example_server[1:], timeout=10)
    assert manifest.name == "voice-coach"
    assert manifest.version == "0.1.0"
    assert [t.name for t in manifest.tools] == [
        "record_audio",
        "analyze_pitch",
        "speech_metrics",
        "assess_pronunciation",
    ]
    assert manifest.tools[0].parameters[0].required is True
    assert manifest.command == sys.executable
    # the manifest survives a JSON round trip
    assert ServerManifest.model_validate(json.loads(manifest.model_dump_json())) == manifest


def test_from_live_timeout_kills_process():
    start = time.monotonic()
    with pytest.raises(ManifestError, match="Timed out"):
        ManifestParser.from_live(sys.executable, [SILENT], timeout=0.5)
    assert time.monotonic() - start < 10


def test_from_live_missing_command():
    with pytest.raises(ManifestError):
        ManifestParser.from_live("definitely-not-a-real-binary-xyz")


def test_resolve(tmp_path, sample_path):
    with pytest.raises(ManifestError):
        ManifestParser.resolve("echo hi", allow_live=False)
    assert ManifestParser.resolve(str(sample_path)).name == "voice-coach"
    (tmp_path / "replin.manifest.json").write_text(sample_path.read_text())
    assert ManifestParser.resolve(str(tmp_path)).name == "voice-coach"
    with pytest.raises(ManifestError):
        ManifestParser.resolve(str(tmp_path.parent))
