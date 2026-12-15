import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from typer.testing import CliRunner

from replin.cli import app
from replin.server import make_server


def _post(port: int, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/convert",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture
def api(tmp_path):
    server = make_server("127.0.0.1", 0, output_root=tmp_path)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1], tmp_path
    server.shutdown()
    server.server_close()


def test_server_convert(api, sample_path):
    port, root = api
    status, body = _post(port, {"source": str(sample_path), "target": "generic_mcp", "out": "o"})
    assert status == 200
    assert body["tools"] == 4 and body["target"] == "generic_mcp"
    assert Path(body["plugin_path"], "mcp.json").is_file()
    assert Path(body["plugin_path"]).is_relative_to(root)

    status, body = _post(port, {"source": str(sample_path), "target": "android"})
    assert status == 200 and body["target"] == "android_shell"

    status, body = _post(port, {"source": str(sample_path), "target": "all", "out": "everything"})
    assert status == 200 and len(body["paths"]) == 5


def test_server_rejections(api, sample_path):
    port, _ = api
    assert _post(port, {"source": str(sample_path), "target": "grok", "out": "../escape"})[0] == 400
    assert _post(port, {"source": "python -c 1", "target": "grok"})[0] == 422  # live disabled
    assert _post(port, {"source": str(sample_path)})[0] == 400
    assert _post(port, {"source": str(sample_path), "target": "bogus"})[0] == 400
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/nope", timeout=5)
    assert exc.value.code == 404


def test_server_health(api):
    port, _ = api
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
        assert json.loads(resp.read()) == {"status": "ok"}


def test_cli_convert_all_and_inspect(tmp_path, sample_path):
    runner = CliRunner()
    result = runner.invoke(app, ["convert", str(sample_path), "all", "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    for t in ("android_shell", "ios_shell", "claude_desktop", "generic_mcp", "grok"):
        assert (tmp_path / "voice-coach" / t).is_dir()

    result = runner.invoke(app, ["inspect", str(sample_path)])
    assert result.exit_code == 0 and "record_audio" in result.output

    result = runner.invoke(app, ["convert", str(sample_path), "bogus", "--out", str(tmp_path)])
    assert result.exit_code == 2
    result = runner.invoke(
        app, ["convert", "ignored", "grok", "-m", str(sample_path), "-o", str(tmp_path)]
    )
    assert result.exit_code == 0


def test_cli_build_payload(tmp_path, sample_path):
    from conftest import EXAMPLE

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["build", str(sample_path), "ios_shell", "--project", str(EXAMPLE), "--out", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output
    assert list((tmp_path / "voice-coach" / "payloads").glob("*-ios_shell-payload.zip"))
    assert list((tmp_path / "voice-coach" / "ios_shell" / "payload").glob("*.zip"))

    result = runner.invoke(
        app, ["convert", str(sample_path), "grok", "--bundle", "binary", "--out", str(tmp_path)]
    )
    assert result.exit_code == 1  # binary mode without --binary

    result = runner.invoke(app, ["--version"])
    assert "0.1.0" in result.output
