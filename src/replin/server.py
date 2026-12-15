"""Tiny hosted-builder HTTP API: POST /convert."""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .source import SourceError

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
MAX_BODY = 1_000_000


class Handler(BaseHTTPRequestHandler):
    """Handles 'POST /convert' with JSON {source, target, out, manifest_file?}.

    Responds with {"plugin_path": ..., "tools": <count>, "target": ...}. target may be a
    bundle target, "all", or "auto" (detect from the server host).
    Class attributes configure behaviour (see make_server):
      allow_live  - permit 'source' to be a command that is executed (dangerous; off by default)
      output_root - 'out' is resolved inside this directory
    """

    allow_live: bool = False
    output_root: Path = Path("dist")
    server_version = "replin/0.1"

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        if self.path == "/health":
            self._send(200, {"status": "ok"})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        if self.path != "/convert":
            self._send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            self._send(400, {"error": "missing or oversized body"})
            return
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("body must be a JSON object")
            source = body["source"]
            target = body["target"]
        except (json.JSONDecodeError, ValueError, KeyError) as exc:
            self._send(400, {"error": f"bad request: {exc}"})
            return

        # imported lazily to keep server start-up cheap
        from .bundler import Bundler
        from .detect import detect_targets
        from .parser import ManifestError
        from .pipeline import slugify
        from .targets import TARGETS, normalize_target
        from .workflow import load_manifest

        root = self.output_root.resolve()
        out = (root / str(body.get("out") or ".")).resolve()
        if out != root and root not in out.parents:
            self._send(400, {"error": "'out' must stay inside the server output root"})
            return
        reasons: dict[str, str] = {}
        try:
            if target == "auto":
                detected = detect_targets()
                targets: tuple[str, ...] = tuple(d.target for d in detected)
                reasons = {d.target: d.reason for d in detected}
            elif target == "all":
                targets = TARGETS
            else:
                target = normalize_target(str(target))
                targets = (target,)
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
            return
        try:
            manifest, _ = load_manifest(
                str(source), body.get("manifest_file"), allow_live=self.allow_live
            )
            bundler = Bundler()
            extra: dict[str, Any] = {}
            if target in ("all", "auto"):
                paths = bundler.bundle_all(manifest, out, targets=targets)
                plugin_path = str(out / slugify(manifest.name))
                extra["paths"] = {k: str(v) for k, v in paths.items()}
                extra["targets"] = list(targets)
                if reasons:
                    extra["reasons"] = reasons
            else:
                plugin_path = str(bundler.bundle(manifest, target, out))
        except (ManifestError, SourceError) as exc:
            self._send(422, {"error": str(exc)})
            return
        except Exception as exc:  # pragma: no cover - defensive
            self._send(500, {"error": f"internal error: {exc}"})
            return
        self._send(
            200,
            {"plugin_path": plugin_path, "tools": manifest.tool_count, "target": target, **extra},
        )

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        sys.stderr.write("[replin-server] " + (format % args) + "\n")


def make_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    allow_live: bool = False,
    output_root: str | Path = "dist",
) -> ThreadingHTTPServer:
    """Create (but do not start) the builder HTTP server."""
    handler = type(
        "ConfiguredHandler",
        (Handler,),
        {"allow_live": allow_live, "output_root": Path(output_root)},
    )
    return ThreadingHTTPServer((host, port), handler)


def serve(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    allow_live: bool = False,
    output_root: str | Path = "dist",
) -> None:
    """Run the builder API until interrupted."""
    server = make_server(host, port, allow_live, output_root)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
