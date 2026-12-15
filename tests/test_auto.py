import json
import shutil
import threading
import types
import urllib.request
from pathlib import Path

import pytest
from typer.testing import CliRunner

from conftest import EXAMPLE
from replin import install, source
from replin.cli import app
from replin.detect import DetectedTarget
from replin.install import adb_push, install_android
from replin.parser import ManifestParser
from replin.pipeline import Pipeline
from replin.server import make_server

DEVICE = {
    "serial": "S1",
    "model": "Pixel",
    "abi": "arm64-v8a",
    "pip_platform": "manylinux2014_aarch64",
}


@pytest.fixture
def repo(tmp_path) -> Path:
    """A local 'repository' whose launch command is declared in mcp.json."""
    import sys

    root = tmp_path / "myrepo"
    root.mkdir()
    shutil.copy(EXAMPLE / "server.py", root / "server.py")
    (root / "mcp.json").write_text(
        json.dumps({"mcpServers": {"voice": {"command": sys.executable, "args": ["server.py"]}}})
    )
    return root


@pytest.fixture
def fake_detect(monkeypatch):
    detected = [
        DetectedTarget("generic_mcp", "test: generic"),
        DetectedTarget("android_shell", "test: android", [DEVICE]),
    ]
    monkeypatch.setattr("replin.detect.detect_targets", lambda *a, **k: detected)
    return detected


def test_auto_is_default_target(tmp_path, repo, fake_detect):
    result = CliRunner().invoke(app, ["convert", str(repo), "--out", str(tmp_path / "out")])
    assert result.exit_code == 0, result.output
    assert "detected generic_mcp" in result.output and "detected android_shell" in result.output
    out = tmp_path / "out" / "voice-coach"
    assert (out / "generic_mcp" / "mcp.json").is_file()
    assert (out / "android_shell" / "plugin.json").is_file()
    # a checked-out repo is packaged automatically
    payloads = sorted(p.name for p in (out / "payloads").iterdir())
    assert any(n.endswith("generic_mcp-payload.tar.gz") for n in payloads)
    assert any(n.endswith("android_shell-payload.zip") for n in payloads)
    assert list((out / "android_shell" / "payload").glob("*.zip"))
    assert "ios_shell" not in {p.name for p in out.iterdir()}


def test_explicit_target_and_no_bundle(tmp_path, repo, fake_detect):
    out = tmp_path / "out"
    result = CliRunner().invoke(
        app,
        ["convert", str(repo), "--target", "claude_desktop", "--bundle", "none", "--out", str(out)],
    )
    assert result.exit_code == 0, result.output
    assert (out / "voice-coach" / "claude_desktop" / "claude_desktop_config.json").is_file()
    assert not (out / "voice-coach" / "payloads").exists()


def test_github_source_via_cli(tmp_path, repo, monkeypatch, fake_detect):
    def fake_clone(argv, timeout):
        shutil.copytree(repo, argv[-1])
        (Path(argv[-1]) / ".git").mkdir()

    monkeypatch.setattr(source, "_default_run", fake_clone)
    result = CliRunner().invoke(
        app, ["inspect", "acme/voice", "--cache-dir", str(tmp_path / "cache")]
    )
    assert result.exit_code == 0, result.output
    assert "record_audio" in result.output
    assert (tmp_path / "cache" / "acme__voice" / ".git").is_dir()


def test_source_errors_are_reported(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    result = CliRunner().invoke(app, ["convert", str(empty), "--out", str(tmp_path / "o")])
    assert result.exit_code == 1 and "Could not discover" in result.output


def test_detect_command(fake_detect):
    runner = CliRunner()
    result = runner.invoke(app, ["detect"])
    assert result.exit_code == 0
    assert "generic_mcp" in result.output and "test: android" in result.output
    data = json.loads(runner.invoke(app, ["detect", "--json"]).output)
    assert [t["target"] for t in data["targets"]] == ["generic_mcp", "android_shell"]
    assert data["host"]["os"]


def test_install_pushes_payload(tmp_path, repo, fake_detect, monkeypatch):
    calls = []
    monkeypatch.setattr(install, "run_command", lambda argv, timeout=5.0: calls.append(argv) or "")
    monkeypatch.setattr(install, "shutil", types.SimpleNamespace(which=lambda n: "/usr/bin/adb"))
    result = CliRunner().invoke(
        app, ["convert", str(repo), "--install", "--out", str(tmp_path / "o")]
    )
    assert result.exit_code == 0, result.output
    assert "install S1: pushed to /sdcard/Download/" in " ".join(result.output.split())
    assert calls and calls[0][:5] == ["/usr/bin/adb", "-s", "S1", "push", calls[0][4]]
    assert calls[0][4].endswith("android_shell-payload.zip")


def test_install_is_stub_safe(tmp_path):
    archive = tmp_path / "p.zip"
    archive.write_bytes(b"x")
    assert install_android(archive, [DEVICE], which=lambda n: None)[0].ok is False
    assert install_android(archive, [], which=lambda n: "adb") == []
    dry = install_android(archive, [DEVICE], which=lambda n: "adb", dry_run=True)
    assert dry[0].ok and "dry run" in dry[0].message
    failed = adb_push(archive, "S1", run=lambda argv, t: None)
    assert not failed.ok
    assert not adb_push(tmp_path / "missing.zip", "S1").ok

    def boom(*a, **k):
        raise RuntimeError("x")

    assert install_android(archive, [DEVICE], which=lambda n: "adb", pusher=boom)[0].ok is False


def test_pipeline_project_dependencies_and_entry_override(tmp_path):
    proj = tmp_path / "proj"
    (proj / "src" / "pkg").mkdir(parents=True)
    (proj / "src" / "pkg" / "__init__.py").write_text("")
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "pkg"\ndependencies = ["httpx>=0.27", "pydantic"]\n'
    )
    calls = []
    manifest = ManifestParser.from_file(EXAMPLE / "sample-manifest.json")
    result = Pipeline(runner=calls.append).build(
        manifest,
        "android_shell",
        tmp_path / "out",
        project=proj,
        entry_command="python",
        entry_args=["-c", "print(1)"],
        platform="manylinux2014_x86_64",
    )
    argv = calls[0]
    assert argv[-2:] == ["httpx>=0.27", "pydantic"]
    assert "manylinux2014_x86_64" in argv and "manylinux2014_aarch64" not in argv
    assert result.entry["args"] == ["-c", "print(1)"]
    assert result.entry["python_path"] == ["site-packages", "app", "app/src"]


def test_server_accepts_auto(tmp_path, fake_detect):
    server = make_server("127.0.0.1", 0, output_root=tmp_path)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/convert",
            data=json.dumps(
                {"source": str(EXAMPLE / "sample-manifest.json"), "target": "auto", "out": "o"}
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read())
    finally:
        server.shutdown()
        server.server_close()
    assert body["targets"] == ["generic_mcp", "android_shell"]
    assert body["reasons"]["android_shell"] == "test: android"
    assert body["tools"] == 4
    assert Path(body["paths"]["generic_mcp"], "mcp.json").is_file()
