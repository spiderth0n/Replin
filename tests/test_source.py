import json
from pathlib import Path

import pytest

from replin import source as src
from replin.source import (
    SourceError,
    discover_launch,
    looks_like_command,
    read_pyproject,
    resolve_source,
    run_setup,
)


def has(*names: str):
    return lambda n: f"/usr/bin/{n}" if n in names else None


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_mcp_json(tmp_path):
    write(
        tmp_path,
        "mcp.json",
        json.dumps(
            {"mcpServers": {"weather": {"command": "node", "args": ["srv.js"], "env": {"K": "v"}}}}
        ),
    )
    write(tmp_path, "package.json", json.dumps({"name": "x", "bin": "cli.js"}))  # lower priority
    spec = discover_launch(tmp_path)
    assert (spec.command, spec.args, spec.env) == ("node", ["srv.js"], {"K": "v"})
    assert spec.name == "weather" and spec.via == "mcp.json" and spec.cwd == tmp_path


def test_server_json_variants(tmp_path):
    cases = {
        "npm": (
            {"registry_type": "npm", "identifier": "@acme/mcp", "version": "1.2.0"},
            ("npx", ["-y", "@acme/mcp@1.2.0"]),
        ),
        "pypi": (
            {"registry_type": "pypi", "identifier": "acme-mcp", "version": "0.3"},
            ("uvx", ["acme-mcp==0.3"]),
        ),
        "oci": (
            {"registry_type": "oci", "identifier": "ghcr.io/acme/mcp:1"},
            ("docker", ["run", "-i", "--rm", "ghcr.io/acme/mcp:1"]),
        ),
    }
    for kind, (pkg, expected) in cases.items():
        root = tmp_path / kind
        write(root, "server.json", json.dumps({"name": "io.acme/mcp", "packages": [pkg]}))
        spec = discover_launch(root)
        assert (spec.command, spec.args) == expected, kind


def test_smithery_yaml(tmp_path):
    write(
        tmp_path,
        "smithery.yaml",
        """startCommand:
  type: stdio
  commandFunction: |-
    (config) => ({ command: 'node', args: ['dist/index.js', '--quiet'] })
""",
    )
    spec = discover_launch(tmp_path)
    assert (spec.command, spec.args) == ("node", ["dist/index.js", "--quiet"])
    assert spec.portable_command == "node"


def test_package_json_bin_and_setup(tmp_path):
    write(
        tmp_path,
        "package.json",
        json.dumps(
            {
                "name": "my-mcp",
                "description": "d",
                "bin": {"other": "./x.js", "my-mcp-server": "./build/index.js"},
                "scripts": {"build": "tsc"},
            }
        ),
    )
    spec = discover_launch(tmp_path)
    assert spec.command == "node"
    assert spec.args == [str((tmp_path / "build/index.js").resolve())]
    assert spec.portable_args == ["build/index.js"]
    assert ["npm", "install"] in spec.setup and ["npm", "run", "build"] in spec.setup
    assert spec.name == "my-mcp" and spec.description == "d"


def test_package_json_scripts_and_sdk_dependency(tmp_path):
    a = tmp_path / "a"
    write(a, "package.json", json.dumps({"name": "a", "scripts": {"start": "node x.js"}}))
    spec = discover_launch(a)
    assert (spec.command, spec.args) == ("npm", ["run", "start", "--silent"])

    b = tmp_path / "b"
    write(
        b,
        "package.json",
        json.dumps({"name": "b", "dependencies": {"@modelcontextprotocol/sdk": "^1.0.0"}}),
    )
    write(b, "dist/index.js", "")
    spec = discover_launch(b)
    assert spec.args == [str((b / "dist/index.js").resolve())]
    assert "@modelcontextprotocol/sdk" in spec.via


def test_pyproject_with_and_without_uvx(tmp_path):
    write(
        tmp_path,
        "pyproject.toml",
        """[project]
name = "coach"
description = "Coach"
dependencies = ["mcp>=1.0", "httpx"]

[project.scripts]
coach-mcp = "coach.server:run"
""",
    )
    with_uv = discover_launch(tmp_path, has("uvx"))
    assert with_uv.command == "uvx"
    assert with_uv.args == ["--from", str(tmp_path.resolve()), "coach-mcp"]
    assert with_uv.portable_command == "python" and "coach.server" in with_uv.portable_args[-1]

    no_uv = discover_launch(tmp_path, has())
    assert no_uv.command == "python3" and no_uv.args[0] == "-c"
    assert "coach.server.run()" in no_uv.args[1]
    assert no_uv.notes

    info = read_pyproject(tmp_path)
    assert info["name"] == "coach" and info["dependencies"] == ["mcp>=1.0", "httpx"]


def test_pyproject_mcp_dependency_without_scripts(tmp_path):
    write(tmp_path, "pyproject.toml", '[project]\nname = "p"\ndependencies = ["fastmcp"]\n')
    write(tmp_path, "server.py", "print(1)")
    spec = discover_launch(tmp_path)
    assert spec.command == "python3" and spec.args == [str((tmp_path / "server.py").resolve())]
    assert spec.name == "p"


def test_dockerfile_and_py_fallback_and_failure(tmp_path):
    d = tmp_path / "d"
    write(d, "Dockerfile", "FROM scratch\n")
    spec = discover_launch(d)
    assert spec.command == "docker" and spec.args[:3] == ["run", "-i", "--rm"]
    assert spec.setup and spec.setup[0][:2] == ["docker", "build"]

    p = tmp_path / "p"
    write(p, "main.py", "")
    assert discover_launch(p).portable_args == ["main.py"]

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(SourceError, match="Could not discover"):
        discover_launch(empty)


def test_resolve_local_dir_and_py_file(tmp_path):
    write(tmp_path, "server.py", "")
    r = resolve_source(str(tmp_path))
    assert r.kind == "local" and r.path == tmp_path.resolve()
    r = resolve_source(str(tmp_path / "server.py"))
    assert r.launch.command == "python3" and r.launch.cwd == tmp_path.resolve()


def test_resolve_npm_and_pypi():
    assert resolve_source("npm:@acme/mcp-x@1.0").launch.args == ["-y", "@acme/mcp-x@1.0"]
    assert resolve_source("@acme/mcp-x").kind == "npm"
    r = resolve_source("pypi:mcp-server-time", which=has("uvx"))
    assert (r.kind, r.launch.command, r.launch.args) == ("pypi", "uvx", ["mcp-server-time"])
    r = resolve_source("uvx:foo==1.0", which=has("pipx"))
    assert (r.launch.command, r.launch.args) == ("pipx", ["run", "foo==1.0"])
    for bad in ("npm:--evil", "pypi:", "npm:a b"):
        with pytest.raises(SourceError):
            resolve_source(bad)
    with pytest.raises(SourceError, match="Cannot interpret"):
        resolve_source("justaname")
    with pytest.raises(SourceError):
        resolve_source("   ")


def make_cloner(calls: list):
    def run(argv: list[str], timeout: float) -> None:
        calls.append(argv)
        dest = Path(argv[-1])
        (dest / ".git").mkdir(parents=True)
        write(dest, "mcp.json", json.dumps({"mcpServers": {"s": {"command": "echo"}}}))
        write(dest, "sub/server.py", "")

    return run


def test_resolve_github_forms(tmp_path):
    calls: list = []
    run = make_cloner(calls)
    r = resolve_source("https://github.com/acme/tool.git", cache_dir=tmp_path, run=run)
    assert r.kind == "github" and r.path == tmp_path / "acme__tool"
    argv = calls[0]
    assert argv[:4] == ["git", "clone", "--depth", "1"] and "--" in argv
    assert "https://github.com/acme/tool.git" in argv

    # cached: no second clone
    resolve_source("acme/tool", cache_dir=tmp_path, run=run)
    assert len(calls) == 1

    r = resolve_source("acme/other@v2", cache_dir=tmp_path, run=run)
    assert "--branch" in calls[1] and "v2" in calls[1]
    assert r.path.name == "acme__other__v2"

    r = resolve_source("https://github.com/acme/mono/tree/main/sub", cache_dir=tmp_path, run=run)
    assert r.path == tmp_path / "acme__mono__main" / "sub"
    assert r.launch.command == "python3"  # discovered server.py inside the subdir

    with pytest.raises(SourceError, match="not found"):
        resolve_source("https://github.com/acme/mono2/tree/main/nope", cache_dir=tmp_path, run=run)


def test_clone_failure_is_source_error(tmp_path):
    def run(argv, timeout):
        raise SourceError("git failed")

    with pytest.raises(SourceError):
        resolve_source("acme/broken", cache_dir=tmp_path, run=run)


def test_local_path_beats_shorthand(tmp_path, monkeypatch):
    write(tmp_path, "acme/tool/server.py", "")
    monkeypatch.chdir(tmp_path)
    assert resolve_source("acme/tool").kind == "local"


def test_looks_like_command(tmp_path):
    assert looks_like_command("npx -y some-mcp")
    assert not looks_like_command("acme/tool")
    assert not looks_like_command(str(tmp_path))


def test_run_setup_uses_runner(tmp_path):
    calls = []
    spec = src.LaunchSpec("node", setup=[["npm", "install"], ["npm", "run", "build"]], cwd=tmp_path)
    run_setup(spec, run=lambda argv, cwd, t: calls.append((argv, cwd)))
    assert calls == [(["npm", "install"], tmp_path), (["npm", "run", "build"], tmp_path)]
