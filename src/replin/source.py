"""Resolve a user-supplied source into a local project and a command that launches its MCP server.

Accepted sources:
  * GitHub URL (https://github.com/owner/repo[/tree/ref[/subdir]]) or owner/repo[@ref] shorthand
    (shallow git clone into a cache directory)
  * a local directory (or a .py file)
  * npm:<package> / npx:<package> or an @scope/name package spec
  * pypi:<package> / pip:<package> / uvx:<package>

Launch discovery looks at mcp.json / .mcp.json, server.json, smithery.yaml, package.json,
pyproject.toml, a Dockerfile, and finally server.py / main.py.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Run = Callable[[list[str], float], None]
Which = Callable[[str], "str | None"]

CLONE_TIMEOUT = 180.0
_NAME = r"[A-Za-z0-9][\w.-]*"
_GITHUB_URL = re.compile(
    rf"^(?:https?://(?:www\.)?|git@)github\.com[/:](?P<owner>{_NAME})/(?P<repo>[\w.-]+?)"
    r"(?:\.git)?(?:/tree/(?P<ref>[\w.-]+)(?:/(?P<sub>.+?))?)?/?$"
)
_SHORTHAND = re.compile(rf"^(?P<owner>{_NAME})/(?P<repo>[\w.-]+)(?:@(?P<ref>[\w./-]+))?$")
_PKG_SPEC = re.compile(r"^[@A-Za-z0-9][\w@./=<>!~^*,\[\]-]*$")
_NODE_ENTRY_CANDIDATES = (
    "dist/index.js",
    "build/index.js",
    "lib/index.js",
    "index.js",
    "src/index.js",
)
_PY_ENTRY_CANDIDATES = ("server.py", "main.py", "app.py")


class SourceError(RuntimeError):
    """Raised when a source cannot be resolved or no launch command can be discovered."""


@dataclass
class LaunchSpec:
    """How to start the MCP server over stdio."""

    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: Path | None = None
    via: str = ""
    name: str | None = None
    description: str = ""
    # Command usable from inside a payload (cwd = the copied project dir), when different.
    portable_command: str | None = None
    portable_args: list[str] | None = None
    # Commands the user must run first (npm install, docker build ...). Never run implicitly.
    setup: list[list[str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class ResolvedSource:
    kind: str  # github | local | npm | pypi
    source: str
    path: Path | None
    launch: LaunchSpec


def default_cache_dir() -> Path:
    env = os.environ.get("REPLIN_CACHE_DIR")
    if env:
        return Path(env)
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "replin" / "sources"


def _default_run(argv: list[str], timeout: float) -> None:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SourceError(f"{argv[0]} failed: {exc}") from exc
    if proc.returncode != 0:
        raise SourceError(f"{' '.join(argv)} failed: {proc.stderr.strip()[-500:]}")


def run_setup(
    spec: LaunchSpec,
    timeout: float = 900.0,
    run: Callable[[list[str], Path | None, float], None] | None = None,
) -> None:
    """Execute a spec's setup commands (opt-in; they run repository-provided build scripts)."""

    def default(argv: list[str], cwd: Path | None, limit: float) -> None:
        try:
            proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=limit)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SourceError(f"{' '.join(argv)} failed: {exc}") from exc
        if proc.returncode != 0:
            raise SourceError(f"{' '.join(argv)} failed: {proc.stderr.strip()[-500:]}")

    for argv in spec.setup:
        (run or default)(argv, spec.cwd, timeout)


# -- source parsing ---------------------------------------------------------------------


def looks_like_command(source: str) -> bool:
    """True for 'npx -y pkg'-style strings (whitespace, not an existing path)."""
    s = source.strip()
    return bool(re.search(r"\s", s)) and not Path(s).expanduser().exists()


def resolve_source(
    source: str,
    cache_dir: str | Path | None = None,
    run: Run | None = None,
    which: Which | None = None,
    refresh: bool = False,
) -> ResolvedSource:
    """Resolve 'source' into a project directory (when there is one) and a launch command."""
    which = which or shutil.which
    s = source.strip()
    if not s:
        raise SourceError("Empty source.")

    for prefix in ("npm:", "npx:"):
        if s.startswith(prefix):
            return _npm(s[len(prefix) :], s)
    for prefix in ("pypi:", "pip:", "uvx:"):
        if s.startswith(prefix):
            return _pypi(s[len(prefix) :], s, which)

    local = Path(s).expanduser()
    if local.exists():
        return _local(local, s, which)

    m = _GITHUB_URL.match(s)
    if m:
        return _github(m["owner"], m["repo"], m["ref"], m["sub"], s, cache_dir, run, which, refresh)
    if s.startswith("@") and "/" in s:
        return _npm(s, s)
    m = _SHORTHAND.match(s)
    if m and not s.startswith((".", "/", "~")):
        return _github(m["owner"], m["repo"], m["ref"], None, s, cache_dir, run, which, refresh)
    raise SourceError(
        f"Cannot interpret source {source!r}. Use a GitHub URL, owner/repo, a local path, "
        "npm:<package> or pypi:<package>."
    )


def _check_spec(spec: str) -> str:
    spec = spec.strip()
    if not spec or spec.startswith("-") or not _PKG_SPEC.match(spec):
        raise SourceError(f"Invalid package spec {spec!r}")
    return spec


def _npm(spec: str, source: str) -> ResolvedSource:
    spec = _check_spec(spec)
    launch = LaunchSpec(
        "npx",
        ["-y", spec],
        via="npm package",
        name=spec.rsplit("/", 1)[-1].split("@")[0] or spec,
        notes=["Runs the published npm package with npx (needs Node.js and network)."],
    )
    return ResolvedSource("npm", source, None, launch)


def _pypi(spec: str, source: str, which: Which) -> ResolvedSource:
    spec = _check_spec(spec)
    name = re.split(r"[=<>!~\[]", spec, maxsplit=1)[0]
    if which("uvx") or not which("pipx"):
        launch = LaunchSpec("uvx", [spec], via="PyPI package", name=name)
        if not which("uvx"):
            launch.notes.append("uvx (from uv) was not found on PATH; install uv to run this.")
    else:
        launch = LaunchSpec("pipx", ["run", spec], via="PyPI package", name=name)
    return ResolvedSource("pypi", source, None, launch)


def _local(path: Path, source: str, which: Which) -> ResolvedSource:
    path = path.resolve()
    if path.is_file():
        if path.suffix == ".py":
            launch = LaunchSpec(
                "python3",
                [str(path)],
                cwd=path.parent,
                via="python file",
                name=path.stem,
                portable_command="python",
                portable_args=[path.name],
            )
            return ResolvedSource("local", source, path.parent, launch)
        path = path.parent
    return ResolvedSource("local", source, path, discover_launch(path, which))


def _github(
    owner: str,
    repo: str,
    ref: str | None,
    sub: str | None,
    source: str,
    cache_dir: str | Path | None,
    run: Run | None,
    which: Which,
    refresh: bool,
) -> ResolvedSource:
    cache = Path(cache_dir) if cache_dir else default_cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / "__".join(p for p in (owner, repo, ref) if p).replace("/", "_")
    if refresh and dest.exists():
        shutil.rmtree(dest)
    if not (dest / ".git").exists():
        if dest.exists():
            shutil.rmtree(dest)
        argv = ["git", "clone", "--depth", "1"]
        if ref:
            argv += ["--branch", ref]
        argv += ["--", f"https://github.com/{owner}/{repo}.git", str(dest)]
        (run or _default_run)(argv, CLONE_TIMEOUT)
    root = dest / sub if sub else dest
    if not root.is_dir():
        raise SourceError(f"Path {sub!r} not found in {owner}/{repo}")
    return ResolvedSource("github", source, root, discover_launch(root, which))


# -- launch discovery -------------------------------------------------------------------


def discover_launch(path: Path, which: Which | None = None) -> LaunchSpec:
    """Work out how to start the MCP server in the project at 'path'."""
    which = which or shutil.which
    for finder in (
        _from_mcp_json,
        _from_server_json,
        _from_smithery,
        _from_package_json,
        _from_pyproject,
        _from_dockerfile,
        _from_py_files,
    ):
        spec = finder(path, which)
        if spec:
            spec.cwd = spec.cwd or path
            spec.name = spec.name or path.name
            return spec
    raise SourceError(
        f"Could not discover how to launch an MCP server in {path} (looked for mcp.json, "
        "server.json, smithery.yaml, package.json, pyproject.toml, Dockerfile, server.py/main.py). "
        "Pass a live command instead, e.g. replin convert 'node dist/index.js'."
    )


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _from_mcp_json(path: Path, which: Which) -> LaunchSpec | None:
    for fname in ("mcp.json", ".mcp.json"):
        data = _read_json(path / fname)
        if not isinstance(data, dict):
            continue
        servers = data.get("mcpServers") or data.get("servers")
        if not isinstance(servers, dict):
            continue
        for name, entry in servers.items():
            if isinstance(entry, dict) and entry.get("command"):
                return LaunchSpec(
                    str(entry["command"]),
                    [str(a) for a in entry.get("args", [])],
                    {str(k): str(v) for k, v in (entry.get("env") or {}).items()},
                    via=fname,
                    name=str(name),
                )
    return None


def _from_server_json(path: Path, which: Which) -> LaunchSpec | None:
    data = _read_json(path / "server.json")
    if not isinstance(data, dict):
        return None
    name = str(data.get("name") or "") or None
    desc = str(data.get("description") or "")
    for pkg in data.get("packages") or []:
        if not isinstance(pkg, dict):
            continue
        kind = str(
            pkg.get("registry_type") or pkg.get("registryType") or pkg.get("registry_name") or ""
        )
        ident = str(pkg.get("identifier") or pkg.get("name") or "")
        version = str(pkg.get("version") or "")
        if not ident:
            continue
        if kind == "npm":
            spec = f"{ident}@{version}" if version else ident
            return LaunchSpec(
                "npx", ["-y", spec], via="server.json (npm)", name=name, description=desc
            )
        if kind in ("pypi", "pip"):
            spec = f"{ident}=={version}" if version else ident
            return LaunchSpec("uvx", [spec], via="server.json (pypi)", name=name, description=desc)
        if kind in ("oci", "docker"):
            return LaunchSpec(
                "docker",
                ["run", "-i", "--rm", ident],
                via="server.json (oci)",
                name=name,
                description=desc,
            )
    return None


def _from_smithery(path: Path, which: Which) -> LaunchSpec | None:
    f = path / "smithery.yaml"
    try:
        text = f.read_text(encoding="utf-8")
    except OSError:
        return None
    cmd = re.search(r"command\s*:\s*['\"]?([\w./\\-]+)['\"]?", text)
    if not cmd:
        return None
    args: list[str] = []
    m = re.search(r"args\s*:\s*\[([^\]]*)\]", text)
    if m:
        args = [a.strip().strip("'\"") for a in m.group(1).split(",") if a.strip()]
    spec = LaunchSpec(cmd.group(1), args, via="smithery.yaml")
    if spec.command in ("node", "python", "python3"):
        spec.portable_command, spec.portable_args = spec.command, list(args)
    return spec


def _from_package_json(path: Path, which: Which) -> LaunchSpec | None:
    data = _read_json(path / "package.json")
    if not isinstance(data, dict):
        return None
    name = str(data.get("name") or "") or None
    desc = str(data.get("description") or "")
    scripts = data.get("scripts") or {}
    deps = {**(data.get("devDependencies") or {}), **(data.get("dependencies") or {})}
    setup: list[list[str]] = []
    notes: list[str] = []
    if not (path / "node_modules").is_dir():
        setup.append(["npm", "install"])
    if "build" in scripts:
        setup.append(["npm", "run", "build"])

    def finish(spec: LaunchSpec) -> LaunchSpec:
        spec.name, spec.description, spec.setup, spec.notes = name, desc, setup, notes
        if setup:
            notes.append("Run setup first: " + " && ".join(" ".join(c) for c in setup))
        return spec

    bin_field = data.get("bin")
    entry: str | None = None
    if isinstance(bin_field, str):
        entry = bin_field
    elif isinstance(bin_field, dict) and bin_field:
        key = next((k for k in bin_field if "mcp" in k.lower()), None) or next(iter(bin_field))
        entry = str(bin_field[key])
    if entry:
        rel = entry[2:] if entry.startswith("./") else entry
        return finish(
            LaunchSpec(
                "node",
                [str((path / rel).resolve())],
                via="package.json bin",
                portable_command="node",
                portable_args=[rel],
            )
        )
    for key in ("mcp", "start:mcp", "serve", "start"):
        if key in scripts:
            return finish(
                LaunchSpec(
                    "npm",
                    ["run", key, "--silent"],
                    via=f"package.json scripts.{key}",
                    portable_command="npm",
                    portable_args=["run", key, "--silent"],
                )
            )
    if "@modelcontextprotocol/sdk" in deps:
        candidates = [str(data["main"])] if data.get("main") else []
        candidates += [c for c in _NODE_ENTRY_CANDIDATES if c not in candidates]
        for rel in candidates:
            rel = rel[2:] if rel.startswith("./") else rel
            if (path / rel).is_file():
                return finish(
                    LaunchSpec(
                        "node",
                        [str((path / rel).resolve())],
                        via="@modelcontextprotocol/sdk dependency",
                        portable_command="node",
                        portable_args=[rel],
                    )
                )
        main = str(data.get("main") or "dist/index.js")
        main = main[2:] if main.startswith("./") else main
        return finish(
            LaunchSpec(
                "node",
                [str((path / main).resolve())],
                via="@modelcontextprotocol/sdk dependency (unbuilt)",
                portable_command="node",
                portable_args=[main],
            )
        )
    return None


def read_pyproject(path: Path) -> dict[str, Any]:
    """Return name/description/scripts/dependencies from pyproject.toml ({} if none)."""
    f = path / "pyproject.toml"
    try:
        text = f.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        import tomllib

        project = (tomllib.loads(text).get("project")) or {}
        return {
            "name": project.get("name"),
            "description": project.get("description", ""),
            "scripts": dict(project.get("scripts") or {}),
            "dependencies": [str(d) for d in project.get("dependencies") or []],
        }
    except ImportError:
        pass
    except ValueError:
        return {}
    # Python 3.10 fallback: a deliberately small regex reader.
    scripts: dict[str, str] = {}
    sec = re.search(r"^\[project\.scripts\]\s*\n(.*?)(?=^\[|\Z)", text, re.S | re.M)
    if sec:
        for m in re.finditer(r"^\s*([\w.-]+)\s*=\s*['\"]([^'\"]+)['\"]", sec.group(1), re.M):
            scripts[m.group(1)] = m.group(2)
    deps: list[str] = []
    m = re.search(r"^dependencies\s*=\s*\[(.*?)\]", text, re.S | re.M)
    if m:
        deps = re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))
    nm = re.search(r"^name\s*=\s*['\"]([^'\"]+)['\"]", text, re.M)
    return {
        "name": nm.group(1) if nm else None,
        "description": "",
        "scripts": scripts,
        "dependencies": deps,
    }


def _is_mcp_dep(dep: str) -> bool:
    base = re.split(r"[\[<>=!~; ]", dep.strip().lower(), maxsplit=1)[0]
    return base in ("mcp", "fastmcp") or base.startswith("mcp-")


def _from_pyproject(path: Path, which: Which) -> LaunchSpec | None:
    info = read_pyproject(path)
    if not info:
        return None
    scripts: dict[str, str] = info.get("scripts") or {}
    has_mcp_dep = any(_is_mcp_dep(d) for d in info.get("dependencies") or [])
    name, desc = info.get("name"), info.get("description") or ""
    if scripts and (has_mcp_dep or any("mcp" in k.lower() for k in scripts) or len(scripts) == 1):
        script = next((k for k in scripts if "mcp" in k.lower()), None) or next(iter(scripts))
        target = scripts[script]
        mod, _, func = target.partition(":")
        snippet = (
            "import sys; sys.path[:0] = ['src', '.']; "
            f"import {mod}; sys.exit({mod}.{func or 'main'}())"
        )
        portable = ("python", ["-c", snippet])
        if which("uvx"):
            return LaunchSpec(
                "uvx",
                ["--from", str(path.resolve()), script],
                via=f"pyproject scripts.{script}",
                name=name,
                description=desc,
                portable_command=portable[0],
                portable_args=portable[1],
            )
        return LaunchSpec(
            "python3",
            ["-c", snippet],
            via=f"pyproject scripts.{script}",
            name=name,
            description=desc,
            portable_command=portable[0],
            portable_args=portable[1],
            notes=["uvx not found; dependencies must already be installed for python3."],
        )
    if has_mcp_dep:
        spec = _from_py_files(path, which)
        if spec:
            spec.via = "mcp dependency + " + spec.via
            spec.name, spec.description = name, desc
            return spec
    return None


def _from_dockerfile(path: Path, which: Which) -> LaunchSpec | None:
    if not (path / "Dockerfile").is_file():
        return None
    slug = re.sub(r"[^a-z0-9._-]+", "-", path.name.lower()).strip("-") or "server"
    tag = f"replin-{slug}"
    return LaunchSpec(
        "docker",
        ["run", "-i", "--rm", tag],
        via="Dockerfile",
        setup=[["docker", "build", "-t", tag, str(path.resolve())]],
        notes=[f"Build the image first: docker build -t {tag} {path}"],
    )


def _from_py_files(path: Path, which: Which) -> LaunchSpec | None:
    for fname in _PY_ENTRY_CANDIDATES:
        if (path / fname).is_file():
            return LaunchSpec(
                "python3",
                [str((path / fname).resolve())],
                via=fname,
                portable_command="python",
                portable_args=[fname],
            )
    return None
