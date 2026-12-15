"""Build a ServerManifest from a static JSON file or by interrogating a live MCP server.

Also converts MCP tool definitions into each bundle target's plugin schema.
"""

from __future__ import annotations

import json
import os
import queue
import shlex
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import __version__
from .models import ServerManifest, Tool
from .sandbox import ANDROID_WS_PORT, URL_SCHEME
from .targets import normalize_target

PROTOCOL_VERSION = "2024-11-05"
MANIFEST_CANDIDATES = ("replin.manifest.json", "manifest.json", "mcp-manifest.json")


class ManifestError(RuntimeError):
    """Raised when a manifest cannot be read or a live server misbehaves."""


class _StdioSession:
    """Newline-delimited JSON-RPC over a child process's stdio."""

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self.proc = proc
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._next_id = 0
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self._lines.put(None)

    def _send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise ManifestError(f"Could not write to server stdin: {exc}") from exc

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def request(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0
    ) -> Any:
        self._next_id += 1
        req_id = self._next_id
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ManifestError(f"Timed out after {timeout}s waiting for {method!r} response")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise ManifestError(
                    f"Timed out after {timeout}s waiting for {method!r} response"
                ) from None
            if line is None:
                raise ManifestError(f"Server exited before answering {method!r}")
            line = line.strip()
            if not line:
                continue
            try:
                reply = json.loads(line)
            except json.JSONDecodeError:
                continue  # stray log output on stdout
            if not isinstance(reply, dict) or reply.get("id") != req_id:
                continue  # notification or unrelated message
            if "error" in reply:
                raise ManifestError(f"{method} failed: {reply['error']}")
            return reply.get("result", {})


def _signal_group(proc: subprocess.Popen[str], sig: int) -> None:
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), sig)
        elif sig == signal.SIGTERM:
            proc.terminate()
        else:
            proc.kill()
    except OSError:
        pass


def _terminate(proc: subprocess.Popen[str]) -> None:
    """Stop the child (and its process group on POSIX) without leaving zombies."""
    try:
        if proc.stdin:
            proc.stdin.close()
    except OSError:
        pass
    if proc.poll() is None:
        _signal_group(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _signal_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
            proc.wait()
    try:
        if proc.stdout:
            proc.stdout.close()
    except OSError:
        pass


def tool_schema_for(tool: Tool, target: str) -> dict[str, Any]:
    """Convert one tool into the plugin schema used by 'target'."""
    target = normalize_target(target)
    schema = tool.json_schema()
    base: dict[str, Any] = {"name": tool.name, "description": tool.description}
    if target in ("claude_desktop", "generic_mcp"):
        return {**base, "inputSchema": schema}
    if target == "grok":
        return {**base, "input_schema": schema}
    if target == "android_shell":
        return {
            **base,
            "parameters": schema,
            "invoke": {
                "transport": "websocket",
                "url": f"ws://127.0.0.1:{ANDROID_WS_PORT}",
                "method": "tools/call",
            },
        }
    # ios_shell
    return {
        **base,
        "parameters": schema,
        "invoke": {
            "transport": "url_scheme",
            "url_template": f"{URL_SCHEME}://invoke?tool={quote(tool.name)}&args=<url-encoded-json>",
            "app_group_reply": True,
        },
    }


class ManifestParser:
    """Create :class:'ServerManifest' objects and convert their tool schemas."""

    @staticmethod
    def from_file(path: str | Path) -> ServerManifest:
        """Load a static JSON manifest."""
        p = Path(path)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return ServerManifest.model_validate(data)
        except FileNotFoundError as exc:
            raise ManifestError(f"Manifest file not found: {p}") from exc
        except (json.JSONDecodeError, ValueError) as exc:
            raise ManifestError(f"Invalid manifest {p}: {exc}") from exc

    @staticmethod
    def from_live(
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        timeout: float = 15.0,
        name: str | None = None,
        cwd: str | Path | None = None,
    ) -> ServerManifest:
        """Spawn an MCP server over stdio, handshake, list tools, then kill it."""
        args = list(args or [])
        env = dict(env or {})
        full_env = {**os.environ, **env}
        resolved = shutil.which(command, path=full_env.get("PATH")) or command
        try:
            proc = subprocess.Popen(
                [resolved, *args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=full_env,
                cwd=str(cwd) if cwd else None,
                text=True,
                encoding="utf-8",
                bufsize=1,
                start_new_session=(os.name == "posix"),
            )
        except OSError as exc:
            raise ManifestError(f"Could not start {command!r}: {exc}") from exc

        try:
            session = _StdioSession(proc)
            init = session.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "replin", "version": __version__},
                },
                timeout=timeout,
            )
            session.notify("notifications/initialized")

            raw_tools: list[dict[str, Any]] = []
            cursor: str | None = None
            while True:
                result = session.request(
                    "tools/list", {"cursor": cursor} if cursor else {}, timeout=timeout
                )
                raw_tools.extend(result.get("tools", []))
                cursor = result.get("nextCursor")
                if not cursor:
                    break
        finally:
            _terminate(proc)

        info = init.get("serverInfo") or {}
        return ServerManifest(
            name=name or info.get("name") or Path(command).name,
            version=str(info.get("version", "0.0.0")),
            description=str(init.get("instructions", "") or ""),
            transport="stdio",
            command=command,
            args=args,
            env=env,
            tools=[Tool.model_validate(t) for t in raw_tools],
        )

    @staticmethod
    def convert_tools(manifest: ServerManifest, target: str) -> list[dict[str, Any]]:
        """Convert every MCP tool definition into the plugin schema of 'target'."""
        return [tool_schema_for(t, target) for t in manifest.tools]

    @classmethod
    def resolve(
        cls,
        source: str,
        manifest_file: str | Path | None = None,
        allow_live: bool = True,
        timeout: float = 15.0,
    ) -> ServerManifest:
        """Turn a CLI/API 'source' into a manifest.

        'source' may be a manifest .json file, a repository directory containing one,
        or (when 'allow_live') a shell-style command that launches a stdio MCP server.
        """
        if manifest_file:
            return cls.from_file(manifest_file)
        path = Path(source)
        if path.is_file() and path.suffix == ".json":
            return cls.from_file(path)
        if path.is_dir():
            for candidate in MANIFEST_CANDIDATES:
                if (path / candidate).is_file():
                    return cls.from_file(path / candidate)
            raise ManifestError(
                f"No manifest ({', '.join(MANIFEST_CANDIDATES)}) found in {path}; "
                "pass --manifest-file or a live server command instead."
            )
        if not allow_live:
            raise ManifestError("Live server sources are disabled; supply a manifest file.")
        parts = shlex.split(source)
        if not parts:
            raise ManifestError("Empty source.")
        return cls.from_live(parts[0], parts[1:], timeout=timeout)
