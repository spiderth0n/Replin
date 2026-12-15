"""Bridges that expose a stdio MCP server to different transports.

* desktop - StdioBridge: plain passthrough.
* android - WebSocketBridge: ws on 0.0.0.0:18765.
* ios     - AppGroupBridge: shared App Group container + replin:// URL scheme + Darwin
            notification signalling (stub).
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlparse

from .sandbox import ANDROID_WS_PORT, URL_SCHEME

DEFAULT_WS_HOST = "0.0.0.0"
DEFAULT_WS_PORT = ANDROID_WS_PORT


class StdioBridge:
    """Passthrough: run the server with this process's stdin/stdout/stderr attached."""

    def __init__(
        self, command: str, args: list[str] | None = None, env: dict[str, str] | None = None
    ) -> None:
        self.command = command
        self.args = list(args or [])
        self.env = dict(env or {})

    def run(self) -> int:
        """Block until the server exits; returns its exit code."""
        proc = subprocess.Popen(
            [self.command, *self.args],
            env={**os.environ, **self.env},
            stdin=sys.stdin,
            stdout=sys.stdout,
            stderr=sys.stderr,
        )
        try:
            return proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            return proc.wait()


class WebSocketBridge:
    """Bridge one MCP stdio server to many WebSocket clients (the Android transport).

    Each WebSocket text frame is one JSON-RPC message. Frames from any client are written to
    the server's stdin as a single line; every line the server prints is broadcast to all
    connected clients.
    """

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        host: str = DEFAULT_WS_HOST,
        port: int = DEFAULT_WS_PORT,
    ) -> None:
        self.command = command
        self.args = list(args or [])
        self.env = dict(env or {})
        self.host = host
        self._requested_port = port
        self._proc: asyncio.subprocess.Process | None = None
        self._server: Any = None
        self._pump_task: asyncio.Task[None] | None = None
        self._clients: set[Any] = set()

    @property
    def port(self) -> int:
        """The bound port (useful when started with port 0)."""
        if self._server is not None and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._requested_port

    async def start(self) -> None:
        from websockets.asyncio.server import serve  # lazy import

        self._proc = await asyncio.create_subprocess_exec(
            self.command,
            *self.args,
            env={**os.environ, **self.env},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=16 * 1024 * 1024,
        )
        self._pump_task = asyncio.create_task(self._pump_stdout())
        self._server = await serve(self._handle_client, self.host, self._requested_port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if self._pump_task is not None:
            self._pump_task.cancel()
            try:
                await self._pump_task
            except asyncio.CancelledError:
                pass
            self._pump_task = None
        if self._proc is not None:
            if self._proc.returncode is None:
                self._proc.terminate()
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=2)
                except asyncio.TimeoutError:
                    self._proc.kill()
                    await self._proc.wait()
            self._proc = None

    async def serve_forever(self) -> None:
        await self.start()
        try:
            assert self._server is not None
            await self._server.serve_forever()
        finally:
            await self.stop()

    def run(self) -> None:
        try:
            asyncio.run(self.serve_forever())
        except KeyboardInterrupt:
            pass

    async def _handle_client(self, websocket: Any) -> None:
        self._clients.add(websocket)
        try:
            async for message in websocket:
                text = message.decode("utf-8") if isinstance(message, bytes) else message
                text = text.replace("\r", "").replace("\n", " ").strip()
                if not text or self._proc is None or self._proc.stdin is None:
                    continue
                self._proc.stdin.write(text.encode("utf-8") + b"\n")
                await self._proc.stdin.drain()
        finally:
            self._clients.discard(websocket)

    async def _pump_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        while True:
            line = await self._proc.stdout.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            for client in list(self._clients):
                try:
                    await client.send(text)
                except Exception:
                    self._clients.discard(client)


def build_invoke_url(
    tool: str, arguments: dict[str, Any] | None = None, request_id: str | None = None
) -> str:
    """Build a replin://invoke?tool=...&args=... URL."""
    query: dict[str, str] = {
        "tool": tool,
        "args": json.dumps(arguments or {}, separators=(",", ":")),
    }
    if request_id:
        query["id"] = request_id
    return f"{URL_SCHEME}://invoke?{urlencode(query, quote_via=quote)}"


def parse_invoke_url(url: str) -> dict[str, Any]:
    """Parse a replin://invoke URL into {'tool', 'arguments', 'id'}; ValueError if malformed."""
    parsed = urlparse(url)
    if parsed.scheme != URL_SCHEME or parsed.netloc != "invoke":
        raise ValueError(f"Not a {URL_SCHEME}://invoke URL: {url!r}")
    query = parse_qs(parsed.query)
    if "tool" not in query:
        raise ValueError("Missing 'tool' query parameter")
    try:
        arguments = json.loads(query.get("args", ["{}"])[0])
    except json.JSONDecodeError as exc:
        raise ValueError(f"'args' is not valid JSON: {exc}") from exc
    if not isinstance(arguments, dict):
        raise ValueError("'args' must be a JSON object")
    return {
        "tool": query["tool"][0],
        "arguments": arguments,
        "id": query.get("id", [None])[0],
    }


class AppGroupBridge:
    """iOS bridge stub: App Group container + URL scheme + Darwin notification signalling.

    Messages are files in 'inbox/' (host app -> extension) and 'outbox/' (extension -> host).
    A replin://invoke URL is converted into a JSON-RPC tools/call request in the inbox.
    Wake-ups use Darwin notifications; here that is a stub that shells out to the macOS
    'notifyutil' tool when available and is a no-op elsewhere. A real iOS build calls
    CFNotificationCenterGetDarwinNotifyCenter from Swift (see the generated Swift stub).
    """

    REQUEST_NOTIFICATION = "com.replin.mcp.request"
    RESPONSE_NOTIFICATION = "com.replin.mcp.response"

    def __init__(
        self, group_id: str = "group.com.example.replin", container: str | Path | None = None
    ) -> None:
        self.group_id = group_id
        if container is None:
            container = os.environ.get("REPLIN_APP_GROUP_DIR") or (
                Path.home() / "Library" / "Group Containers" / group_id
            )
        self.container = Path(container)
        self.inbox = self.container / "inbox"
        self.outbox = self.container / "outbox"
        self._counter = 0

    def ensure_dirs(self) -> None:
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.outbox.mkdir(parents=True, exist_ok=True)

    def send_request(self, message: dict[str, Any]) -> Path:
        """Drop a JSON-RPC request in the inbox and signal the extension."""
        self.ensure_dirs()
        self._counter += 1
        path = self.inbox / f"{self._counter:08d}-{os.getpid()}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(message), encoding="utf-8")
        tmp.replace(path)
        self.notify(self.REQUEST_NOTIFICATION)
        return path

    def handle_url(self, url: str) -> Path:
        """Turn a replin://invoke URL into a tools/call request in the inbox."""
        call = parse_invoke_url(url)
        message = {
            "jsonrpc": "2.0",
            "id": call["id"] or str(uuid.uuid4()),
            "method": "tools/call",
            "params": {"name": call["tool"], "arguments": call["arguments"]},
        }
        return self.send_request(message)

    def poll_responses(self) -> list[dict[str, Any]]:
        """Collect and delete responses the extension left in the outbox."""
        self.ensure_dirs()
        responses: list[dict[str, Any]] = []
        for file in sorted(self.outbox.glob("*.json")):
            try:
                responses.append(json.loads(file.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
            file.unlink(missing_ok=True)
        return responses

    def notify(self, name: str) -> bool:
        """Post a Darwin notification (stub). Returns True if one was actually posted."""
        if sys.platform != "darwin":
            return False
        try:
            subprocess.run(["notifyutil", "-p", name], check=True, capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return False
        return True


BRIDGES: dict[str, type] = {
    "android": WebSocketBridge,
    "ios": AppGroupBridge,
    "desktop": StdioBridge,
}


def bridge_for(target: str) -> type:
    """Bridge class used by a bundle target (or sandbox platform name)."""
    from .sandbox import profile_for

    return BRIDGES[profile_for(target).name]
