"""Build pipeline: package an MCP server so it can run headless inside a mobile/desktop app.

Two payload flavours are supported:

* python - a Python environment: the project source (optional), vendored dependencies
  ('pip install --target' or 'pip download' wheels), a launcher script and a payload manifest
  describing the entry command.
* binary - a prebuilt executable: copied into the payload with a SHA-256 checksum.

Either way the result is one archive (zip or tar.gz, chosen per target) plus a '.sha256' file.
pip is invoked through an injectable 'runner', so tests (and offline users) never need a network.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import __version__
from .models import ServerManifest
from .source import read_pyproject
from .targets import normalize_target

Runner = Callable[[list[str]], None]

ARCHIVE_FORMAT: dict[str, str] = {
    "android_shell": "zip",
    "ios_shell": "zip",
    "claude_desktop": "tar.gz",
    "generic_mcp": "tar.gz",
    "grok": "tar.gz",
}

# Extra pip flags so wheels match the device rather than the build machine.
PIP_PLATFORM_ARGS: dict[str, list[str]] = {
    "android_shell": ["--platform", "manylinux2014_aarch64", "--only-binary=:all:"],
    "ios_shell": ["--platform", "ios_13_0_arm64_iphoneos", "--only-binary=:all:"],
}

COPY_IGNORE = shutil.ignore_patterns(
    ".git",
    "__pycache__",
    "*.pyc",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "demo-out",
    ".pytest_cache",
    ".ruff_cache",
    "*.egg-info",
)

LAUNCHER_PY = '''#!/usr/bin/env python3
"""Replin payload launcher: runs the packaged MCP server headless (stdio)."""
import json
import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
manifest = json.loads((root / "payload-manifest.json").read_text(encoding="utf-8"))
entry = manifest["entry"]

env = dict(os.environ)
env.update(entry.get("env", {}))
paths = [str((root / p).resolve()) for p in entry.get("python_path", [])]
if paths:
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(paths + ([existing] if existing else []))

command = entry["command"]
if command in ("python", "python3"):
    command = sys.executable
elif manifest["mode"] == "binary":
    command = str((root / command).resolve())

os.chdir((root / entry.get("cwd", ".")).resolve())
os.execvpe(command, [command, *entry.get("args", [])], env)
'''


class PipelineError(RuntimeError):
    """Raised when a payload cannot be built."""


@dataclass
class PayloadResult:
    """Outcome of a payload build."""

    target: str
    mode: str
    archive: Path
    sha256: str
    size_bytes: int
    entry: dict[str, Any]
    file_count: int

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["archive"] = str(self.archive)
        return data


def slugify(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "plugin"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_pip(argv: list[str]) -> None:
    """Default runner: execute pip (needs network unless everything is cached)."""
    proc = subprocess.run(argv, capture_output=True, text=True)
    if proc.returncode != 0:
        raise PipelineError(
            f"pip failed ({proc.returncode}): {' '.join(argv)}\n{proc.stderr[-2000:]}"
        )


class Pipeline:
    """Create payload archives for a manifest."""

    def __init__(self, runner: Runner | None = None, python: str | None = None) -> None:
        self.runner: Runner = runner or run_pip
        self.python = python or sys.executable

    def build(
        self,
        manifest: ServerManifest,
        target: str,
        out: str | Path,
        mode: str = "python",
        project: str | Path | None = None,
        requirements: Sequence[str] | None = None,
        requirements_file: str | Path | None = None,
        binary: str | Path | None = None,
        python_version: str | None = None,
        download_only: bool = False,
        archive_format: str | None = None,
        entry_command: str | None = None,
        entry_args: Sequence[str] | None = None,
        platform: str | None = None,
    ) -> PayloadResult:
        """Build a payload archive under '<out>/<name>/payloads/'."""
        target = normalize_target(target)
        fmt = archive_format or ARCHIVE_FORMAT[target]
        if fmt not in ("zip", "tar.gz"):
            raise PipelineError(f"Unsupported archive format {fmt!r}")
        slug = slugify(manifest.name)
        dest_dir = Path(out) / slug / "payloads"
        dest_dir.mkdir(parents=True, exist_ok=True)
        archive = dest_dir / f"{slug}-{manifest.version}-{target}-payload.{fmt}"

        with tempfile.TemporaryDirectory(prefix="replin-payload-") as tmp:
            root = Path(tmp) / f"{slug}-payload"
            root.mkdir()
            if mode == "python":
                entry = self._python_payload(
                    manifest,
                    target,
                    root,
                    project,
                    list(requirements or []),
                    requirements_file,
                    python_version,
                    download_only,
                    entry_command,
                    entry_args,
                    platform,
                )
            elif mode == "binary":
                entry = self._binary_payload(manifest, root, binary)
            else:
                raise PipelineError(f"Unknown mode {mode!r}; use 'python' or 'binary'")
            files = self._write_manifest(manifest, target, mode, entry, root)
            _make_archive(root, archive, fmt)

        digest = sha256_file(archive)
        (archive.parent / (archive.name + ".sha256")).write_text(
            f"{digest}  {archive.name}\n", encoding="utf-8"
        )
        return PayloadResult(
            target=target,
            mode=mode,
            archive=archive,
            sha256=digest,
            size_bytes=archive.stat().st_size,
            entry=entry,
            file_count=files,
        )

    # -- python payload ------------------------------------------------------------
    def _python_payload(
        self,
        manifest: ServerManifest,
        target: str,
        root: Path,
        project: str | Path | None,
        requirements: list[str],
        requirements_file: str | Path | None,
        python_version: str | None,
        download_only: bool,
        entry_command: str | None = None,
        entry_args: Sequence[str] | None = None,
        platform_tag: str | None = None,
    ) -> dict[str, Any]:
        site = root / "site-packages"
        site.mkdir()
        cwd = "."
        python_path = ["site-packages"]
        if project is not None:
            src = Path(project)
            if not src.is_dir():
                raise PipelineError(f"Project directory not found: {src}")
            shutil.copytree(src, root / "app", ignore=COPY_IGNORE)
            cwd = "app"
            python_path.append("app")
            if (src / "src").is_dir():
                python_path.append("app/src")
            if not requirements and requirements_file is None:
                auto = src / "requirements.txt"
                if auto.is_file():
                    requirements_file = auto
                else:
                    requirements = [str(d) for d in read_pyproject(src).get("dependencies") or []]

        pip_reqs: list[str] = []
        if requirements_file is not None:
            rf = Path(requirements_file)
            if not rf.is_file():
                raise PipelineError(f"Requirements file not found: {rf}")
            pip_reqs += ["-r", str(rf.resolve())]
        pip_reqs += requirements
        if pip_reqs:
            if platform_tag:
                platform_args = ["--platform", platform_tag, "--only-binary=:all:"]
            else:
                platform_args = list(PIP_PLATFORM_ARGS.get(target, []))
            if python_version:
                platform_args += ["--python-version", python_version, "--implementation", "cp"]
            common = ["--disable-pip-version-check", "--no-input"]
            if download_only:
                wheels = root / "wheels"
                wheels.mkdir()
                argv = [self.python, "-m", "pip", "download", "-d", str(wheels), *common]
            else:
                argv = [self.python, "-m", "pip", "install", "--target", str(site), *common]
            self.runner([*argv, *platform_args, *pip_reqs])
        else:
            (site / ".keep").write_text("no third-party dependencies\n", encoding="utf-8")

        entry = {
            "command": entry_command or manifest.command or "python",
            "args": list(entry_args) if entry_args is not None else list(manifest.args),
            "cwd": cwd,
            "env": dict(manifest.env),
            "python_path": python_path,
        }
        (root / "launcher.py").write_text(LAUNCHER_PY, encoding="utf-8")
        sh = root / "launcher.sh"
        sh.write_text(
            "#!/bin/sh\n"
            'DIR="$(cd "$(dirname "$0")" && pwd)"\n'
            'PY="$PYTHON"\n'
            '[ -z "$PY" ] && PY=python3\n'
            'exec "$PY" "$DIR/launcher.py" "$@"\n',
            encoding="utf-8",
        )
        _make_executable(sh)
        return entry

    # -- binary payload ------------------------------------------------------------
    def _binary_payload(
        self, manifest: ServerManifest, root: Path, binary: str | Path | None
    ) -> dict[str, Any]:
        if binary is None:
            raise PipelineError("binary mode requires a path to a prebuilt binary")
        src = Path(binary)
        if not src.is_file():
            raise PipelineError(f"Binary not found: {src}")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        dest = bin_dir / src.name
        shutil.copy2(src, dest)
        _make_executable(dest)
        (bin_dir / (src.name + ".sha256")).write_text(
            f"{sha256_file(dest)}  {src.name}\n", encoding="utf-8"
        )
        entry = {
            "command": f"bin/{src.name}",
            "args": list(manifest.args),
            "cwd": ".",
            "env": dict(manifest.env),
            "python_path": [],
        }
        sh = root / "launcher.sh"
        sh.write_text(
            "#!/bin/sh\n"
            'DIR="$(cd "$(dirname "$0")" && pwd)"\n'
            f'exec "$DIR/bin/{src.name}" {" ".join(shlex.quote(a) for a in manifest.args)} "$@"\n',
            encoding="utf-8",
        )
        _make_executable(sh)
        (root / "launcher.py").write_text(LAUNCHER_PY, encoding="utf-8")
        return entry

    # -- common --------------------------------------------------------------------
    @staticmethod
    def _write_manifest(
        manifest: ServerManifest, target: str, mode: str, entry: dict[str, Any], root: Path
    ) -> int:
        checksums = {
            p.relative_to(root).as_posix(): sha256_file(p)
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }
        payload_manifest = {
            "name": manifest.name,
            "version": manifest.version,
            "target": target,
            "mode": mode,
            "generator": f"replin {__version__}",
            "entry": entry,
            "files": checksums,
        }
        (root / "payload-manifest.json").write_text(
            json.dumps(payload_manifest, indent=2) + "\n", encoding="utf-8"
        )
        return len(checksums) + 1


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _make_archive(root: Path, dest: Path, fmt: str) -> None:
    dest.unlink(missing_ok=True)
    members = sorted(root.rglob("*"))
    if fmt == "tar.gz":
        with tarfile.open(dest, "w:gz") as tar:
            tar.add(root, arcname=root.name, recursive=False)
            for p in members:
                tar.add(p, arcname=f"{root.name}/{p.relative_to(root).as_posix()}", recursive=False)
    else:
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in members:
                arc = f"{root.name}/{p.relative_to(root).as_posix()}"
                if p.is_file():
                    zf.write(p, arc)
