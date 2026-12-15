import json
from pathlib import Path

import pytest

from replin.bundler import Bundler
from replin.parser import ManifestParser
from replin.targets import PRIMARY_TARGETS, TARGETS

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def manifest(sample_path):
    return ManifestParser.from_file(sample_path)


@pytest.mark.parametrize("target", TARGETS)
def test_bundle_each_target(tmp_path, manifest, target):
    path = Bundler().bundle(manifest, target, tmp_path)
    assert path == tmp_path / "voice-coach" / target
    assert any(path.iterdir())


def test_four_primary_targets():
    assert set(PRIMARY_TARGETS) == {"android_shell", "ios_shell", "claude_desktop", "generic_mcp"}


def test_claude_and_generic(tmp_path, manifest):
    b = Bundler()
    claude = b.bundle(manifest, "claude_desktop", tmp_path)
    cfg = json.loads((claude / "claude_desktop_config.json").read_text())
    entry = cfg["mcpServers"]["voice-coach"]
    assert entry["command"] == "python" and entry["args"] == ["server.py"]
    assert entry["env"] == {"VOICE_COACH_MODEL": "small"}
    assert json.loads((claude / "tools.json").read_text())[0]["name"] == "record_audio"

    generic = b.bundle(manifest, "generic_mcp", tmp_path)
    mcp = json.loads((generic / "mcp.json").read_text())
    assert mcp == cfg
    tools = json.loads((generic / "tools.json").read_text())
    assert [t["name"] for t in tools][-1] == "assess_pronunciation"
    assert json.loads((generic / "replin-sandbox.json").read_text())["mode"] == "native_stdio"


def test_grok_matches_schema(tmp_path, manifest):
    grok = json.loads(
        (Bundler().bundle(manifest, "grok", tmp_path) / "grok-plugin.json").read_text()
    )
    schema = json.loads((ROOT / "templates" / "grok" / "plugin.schema.json").read_text())
    assert set(schema["required"]) <= set(grok)
    assert len(grok["tools"]) == 4 and grok["sandbox"]["mode"] == "native_stdio"
    assert all("input_schema" in t for t in grok["tools"])


def test_android(tmp_path, manifest):
    android = Bundler().bundle(manifest, "android_shell", tmp_path)
    plugin = json.loads((android / "plugin.json").read_text())
    assert plugin["sandbox"]["mode"] == "foreground_service"
    assert plugin["sandbox"]["foreground_notification"]["channel_id"] == "replin_mcp_service"
    assert "android.permission.RECORD_AUDIO" in plugin["permissions"]
    assert plugin["tools"][0]["invoke"]["transport"] == "websocket"
    kt = (android / "McpForegroundService.kt").read_text()
    assert "class McpForegroundService" in kt
    assert '"replin_mcp_service"' in kt and '"MCP server running"' in kt
    assert "WS_PORT = 18765" in kt
    assert "foregroundServiceType" in (android / "AndroidManifest.snippet.xml").read_text()
    assert (android / "INTEGRATION.md").is_file()


def test_ios(tmp_path, manifest):
    ios = Bundler().bundle(manifest, "ios_shell", tmp_path)
    plugin = json.loads((ios / "plugin.json").read_text())
    assert plugin["sandbox"]["cpu_limit_seconds"] == 30
    assert plugin["sandbox"]["suspension"]["on_resume"]
    assert plugin["tools"][0]["invoke"]["transport"] == "url_scheme"
    swift = (ios / "McpBridgeExtension.swift").read_text()
    assert "McpBridgeExtension" in swift and "prepareForSuspension" in swift
    assert 'urlScheme = "replin"' in swift
    plist = (ios / "Info.plist.snippet.xml").read_text()
    assert "UIBackgroundModes" in plist and "<string>audio</string>" in plist
    assert (ios / "INTEGRATION.md").is_file()


def test_bundle_all_and_alias(tmp_path, manifest):
    paths = Bundler().bundle_all(manifest, tmp_path)
    assert set(paths) == set(TARGETS)
    assert Bundler().bundle(manifest, "android", tmp_path).name == "android_shell"


def test_bundle_unknown_target(tmp_path, manifest):
    with pytest.raises(ValueError):
        Bundler().bundle(manifest, "nope", tmp_path)


def test_bundle_without_repo_templates(tmp_path, manifest):
    b = Bundler(templates_dir=tmp_path / "none")
    for target in PRIMARY_TARGETS:
        assert any(b.bundle(manifest, target, tmp_path / "o").iterdir())
