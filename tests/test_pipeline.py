import hashlib
import json
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from conftest import EXAMPLE
from replin.bundler import Bundler
from replin.parser import ManifestParser
from replin.pipeline import Pipeline, PipelineError, sha256_file


class FakePip:
    """Records pip invocations and fabricates installed files; never touches the network."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> None:
        self.calls.append(argv)
        if "--target" in argv:
            target = Path(argv[argv.index("--target") + 1])
            (target / "fakepkg").mkdir()
            (target / "fakepkg" / "__init__.py").write_text("VALUE = 42\n")
        if "-d" in argv:
            wheels = Path(argv[argv.index("-d") + 1])
            (wheels / "fakepkg-1.0-py3-none-any.whl").write_bytes(b"wheel")


@pytest.fixture
def manifest(sample_path):
    return ManifestParser.from_file(sample_path)


def names(archive: Path) -> list[str]:
    if archive.suffix == ".zip":
        return zipfile.ZipFile(archive).namelist()
    return tarfile.open(archive).getnames()


def test_python_payload_zip_android(tmp_path, manifest):
    pip = FakePip()
    result = Pipeline(runner=pip).build(
        manifest, "android_shell", tmp_path, project=EXAMPLE, requirements=["fakepkg==1.0"]
    )
    assert result.archive.suffix == ".zip"
    assert result.archive.parent == tmp_path / "voice-coach" / "payloads"
    got = names(result.archive)
    root = "voice-coach-payload"
    for expected in (
        "launcher.py",
        "launcher.sh",
        "payload-manifest.json",
        "app/server.py",
        "site-packages/fakepkg/__init__.py",
    ):
        assert f"{root}/{expected}" in got
    assert not any("__pycache__" in n for n in got)

    argv = pip.calls[0]
    assert argv[1:4] == ["-m", "pip", "install"] and "--target" in argv
    assert "manylinux2014_aarch64" in argv and "--only-binary=:all:" in argv
    assert argv[-1] == "fakepkg==1.0"

    # checksum written and correct
    sha_file = Path(str(result.archive) + ".sha256")
    assert sha_file.read_text().split()[0] == result.sha256 == sha256_file(result.archive)
    assert result.entry["cwd"] == "app" and result.entry["args"] == ["server.py"]


def test_python_payload_ios_download_only(tmp_path, manifest):
    pip = FakePip()
    result = Pipeline(runner=pip).build(
        manifest,
        "ios_shell",
        tmp_path,
        requirements=["fakepkg"],
        download_only=True,
        python_version="3.13",
    )
    argv = pip.calls[0]
    assert argv[3] == "download" and "ios_13_0_arm64_iphoneos" in argv
    assert "--python-version" in argv
    assert any(n.endswith(".whl") for n in names(result.archive))


def test_desktop_payload_is_tarball_and_no_deps_skips_pip(tmp_path, manifest):
    pip = FakePip()
    result = Pipeline(runner=pip).build(manifest, "generic_mcp", tmp_path, project=EXAMPLE)
    assert result.archive.name.endswith(".tar.gz")
    assert pip.calls == []


def test_payload_launcher_actually_runs(tmp_path, manifest):
    result = Pipeline(runner=FakePip()).build(manifest, "claude_desktop", tmp_path, project=EXAMPLE)
    with tarfile.open(result.archive) as tar:
        tar.extractall(tmp_path / "x", filter="data")
    root = tmp_path / "x" / "voice-coach-payload"
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
    proc = subprocess.run(
        [sys.executable, str(root / "launcher.py")],
        input=request,
        capture_output=True,
        text=True,
        timeout=20,
    )
    reply = json.loads(proc.stdout.splitlines()[0])
    assert len(reply["result"]["tools"]) == 4

    pm = json.loads((root / "payload-manifest.json").read_text())
    for rel, digest in pm["files"].items():
        assert hashlib.sha256((root / rel).read_bytes()).hexdigest() == digest


def test_binary_payload(tmp_path, manifest):
    binary = tmp_path / "voice-coach-arm64"
    binary.write_bytes(b"\x7fELF-not-really")
    result = Pipeline().build(
        manifest, "android_shell", tmp_path / "out", mode="binary", binary=binary
    )
    got = names(result.archive)
    assert "voice-coach-payload/bin/voice-coach-arm64" in got
    assert "voice-coach-payload/bin/voice-coach-arm64.sha256" in got
    assert result.entry["command"] == "bin/voice-coach-arm64"
    with zipfile.ZipFile(result.archive) as zf:
        pm = json.loads(zf.read("voice-coach-payload/payload-manifest.json"))
    expected = hashlib.sha256(binary.read_bytes()).hexdigest()
    assert pm["files"]["bin/voice-coach-arm64"] == expected
    assert pm["mode"] == "binary"


def test_pipeline_errors(tmp_path, manifest):
    with pytest.raises(PipelineError):
        Pipeline().build(manifest, "android_shell", tmp_path, mode="binary")
    with pytest.raises(PipelineError):
        Pipeline().build(manifest, "android_shell", tmp_path, mode="binary", binary=tmp_path / "x")
    with pytest.raises(PipelineError):
        Pipeline().build(manifest, "android_shell", tmp_path, mode="docker")
    with pytest.raises(PipelineError):
        Pipeline().build(manifest, "android_shell", tmp_path, project=tmp_path / "missing")


def test_bundler_attaches_payload(tmp_path, manifest):
    payload = Pipeline(runner=FakePip()).build(manifest, "android_shell", tmp_path, project=EXAMPLE)
    android = Bundler().bundle(manifest, "android_shell", tmp_path, payload)
    plugin = json.loads((android / "plugin.json").read_text())
    assert plugin["payload"]["sha256"] == payload.sha256
    assert (android / plugin["payload"]["archive"]).is_file()

    payload2 = Pipeline(runner=FakePip()).build(manifest, "generic_mcp", tmp_path, project=EXAMPLE)
    generic = Bundler().bundle(manifest, "generic_mcp", tmp_path, payload2)
    assert json.loads((generic / "payload.json").read_text())["sha256"] == payload2.sha256
