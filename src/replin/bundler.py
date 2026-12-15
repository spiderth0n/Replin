"""Bundle a ServerManifest into a plugin package for a given client target."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from . import __version__
from .models import ServerManifest
from .parser import ManifestParser
from .pipeline import PayloadResult, slugify
from .sandbox import ANDROID_WS_PORT, URL_SCHEME, profile_for
from .targets import PRIMARY_TARGETS, TARGETS, normalize_target

__all__ = ["TARGETS", "PRIMARY_TARGETS", "Bundler", "render_template"]

_REPO_TEMPLATES = Path(__file__).resolve().parents[2] / "templates"

_DEFAULT_MCP_TEMPLATE = """{
  "mcpServers": {
    {{ name | tojson }}: {
      "command": {{ command | tojson }},
      "args": {{ args | tojson }},
      "env": {{ env | tojson }}
    }
  }
}
"""

_DEFAULT_ANDROID_SNIPPET = """<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <uses-permission android:name="android.permission.RECORD_AUDIO" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE_MICROPHONE" />
    <uses-permission android:name="android.permission.POST_NOTIFICATIONS" />
    <uses-permission android:name="android.permission.INTERNET" />
    <application>
        <service
            android:name=".McpForegroundService"
            android:exported="false"
            android:foregroundServiceType="microphone" />
    </application>
</manifest>
"""

_DEFAULT_IOS_SNIPPET = """<plist version="1.0">
<dict>
    <key>UIBackgroundModes</key>
    <array>
        <string>audio</string>
    </array>
    <key>CFBundleURLTypes</key>
    <array>
        <dict>
            <key>CFBundleURLName</key>
            <string>com.replin.mcp</string>
            <key>CFBundleURLSchemes</key>
            <array>
                <string>replin</string>
            </array>
        </dict>
    </array>
    <key>NSMicrophoneUsageDescription</key>
    <string>This plugin records audio for MCP tools.</string>
</dict>
</plist>
"""

_TOJSON = re.compile(r"\{\{\s*(\w+)\s*\|\s*tojson\s*\}\}")
_PLAIN = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def render_template(text: str, context: dict[str, Any]) -> str:
    """Render '{{ x }}' / '{{ x | tojson }}' templates (real Jinja2 if installed, else built-in)."""
    try:
        from jinja2 import Environment  # type: ignore[import-not-found]

        return Environment(keep_trailing_newline=True).from_string(text).render(**context)
    except ImportError:
        text = _TOJSON.sub(lambda m: json.dumps(context[m.group(1)]), text)
        return _PLAIN.sub(lambda m: str(context[m.group(1)]), text)


def _package_name(name: str) -> str:
    ident = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "plugin"
    if ident[0].isdigit():
        ident = "p" + ident
    return "com.replin.plugin." + ident


def _kt(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("$", "\\$")


def _swift(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


class Bundler:
    """Write plugin packages for a manifest."""

    def __init__(self, templates_dir: str | Path | None = None) -> None:
        self.templates_dir = Path(templates_dir) if templates_dir else _REPO_TEMPLATES

    # -- public API ------------------------------------------------------------------
    def bundle(
        self,
        manifest: ServerManifest,
        target: str,
        out: str | Path,
        payload: PayloadResult | None = None,
    ) -> Path:
        """Bundle for one target; returns the directory containing the plugin files."""
        target = normalize_target(target)
        plugin_dir = Path(out) / slugify(manifest.name) / target
        plugin_dir.mkdir(parents=True, exist_ok=True)
        payload_info = self._attach_payload(payload, plugin_dir) if payload else None
        getattr(self, f"_bundle_{target}")(manifest, plugin_dir, payload_info)
        if payload_info and target in ("claude_desktop", "generic_mcp"):
            self._write_json(plugin_dir / "payload.json", payload_info)
        return plugin_dir

    def bundle_all(
        self,
        manifest: ServerManifest,
        out: str | Path,
        payloads: dict[str, PayloadResult] | None = None,
        targets: tuple[str, ...] = TARGETS,
    ) -> dict[str, Path]:
        payloads = payloads or {}
        return {t: self.bundle(manifest, t, out, payloads.get(t)) for t in targets}

    # -- helpers -----------------------------------------------------------------------
    def _template(self, rel: str, default: str) -> str:
        path = self.templates_dir / rel
        return path.read_text(encoding="utf-8") if path.is_file() else default

    @staticmethod
    def _write_json(path: Path, data: Any) -> None:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    @staticmethod
    def _attach_payload(payload: PayloadResult, plugin_dir: Path) -> dict[str, Any]:
        """Copy the payload archive next to the plugin and describe it."""
        pdir = plugin_dir / "payload"
        pdir.mkdir(exist_ok=True)
        shutil.copy2(payload.archive, pdir / payload.archive.name)
        sha_file = payload.archive.parent / (payload.archive.name + ".sha256")
        if sha_file.is_file():
            shutil.copy2(sha_file, pdir / sha_file.name)
        return {
            "archive": f"payload/{payload.archive.name}",
            "sha256": payload.sha256,
            "size_bytes": payload.size_bytes,
            "mode": payload.mode,
            "entry": payload.entry,
        }

    def _plugin_json(
        self, manifest: ServerManifest, target: str, payload_info: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Common plugin.json payload with the sandbox profile and target schemas injected."""
        sandbox = profile_for(target)
        permissions = sorted({*manifest.permissions, *sandbox.permissions})
        data: dict[str, Any] = {
            "name": manifest.name,
            "version": manifest.version,
            "description": manifest.description,
            "generator": f"replin {__version__}",
            "target": target,
            "transport": manifest.transport,
            "command": manifest.command,
            "args": manifest.args,
            "env": manifest.env,
            "models": manifest.models,
            "size_mb": manifest.size_mb,
            "permissions": permissions,
            "tools": ManifestParser.convert_tools(manifest, target),
            "sandbox": sandbox.to_dict(),
        }
        if payload_info:
            data["payload"] = payload_info
        return data

    def _mcp_config(self, manifest: ServerManifest, rel: str) -> dict[str, Any]:
        rendered = render_template(
            self._template(rel, _DEFAULT_MCP_TEMPLATE),
            {
                "name": manifest.name,
                "command": manifest.command,
                "args": manifest.args,
                "env": manifest.env,
            },
        )
        return json.loads(rendered)  # validates the rendered template

    # -- targets -----------------------------------------------------------------------
    def _bundle_claude_desktop(self, manifest: ServerManifest, d: Path, payload: Any) -> None:
        config = self._mcp_config(manifest, "claude_desktop/mcp_entry.json.j2")
        self._write_json(d / "claude_desktop_config.json", config)
        self._write_json(d / "tools.json", ManifestParser.convert_tools(manifest, "claude_desktop"))
        self._write_json(d / "replin-sandbox.json", profile_for("claude_desktop").to_dict())

    def _bundle_generic_mcp(self, manifest: ServerManifest, d: Path, payload: Any) -> None:
        config = self._mcp_config(manifest, "generic_mcp/mcp.json.j2")
        self._write_json(d / "mcp.json", config)
        self._write_json(d / "tools.json", ManifestParser.convert_tools(manifest, "generic_mcp"))
        self._write_json(d / "replin-sandbox.json", profile_for("generic_mcp").to_dict())

    def _bundle_grok(self, manifest: ServerManifest, d: Path, payload: Any) -> None:
        data = self._plugin_json(manifest, "grok", payload)
        data["schema_version"] = "1.0"
        self._write_json(d / "grok-plugin.json", data)

    def _bundle_android_shell(self, manifest: ServerManifest, d: Path, payload: Any) -> None:
        self._write_json(d / "plugin.json", self._plugin_json(manifest, "android_shell", payload))
        package = _package_name(manifest.name)
        notif = profile_for("android_shell").foreground_notification or {}
        kotlin = (
            _KOTLIN_SERVICE.replace("__PACKAGE__", package)
            .replace("__COMMAND__", _kt(manifest.command))
            .replace("__ARGS__", ", ".join(_kt(a) for a in manifest.args))
            .replace("__NAME__", _kt(manifest.name))
            .replace("__CHANNEL_ID__", _kt(notif.get("channel_id", "replin_mcp_service")))
            .replace("__CHANNEL_NAME__", _kt(notif.get("channel_name", "Replin MCP server")))
            .replace("__NOTIF_TITLE__", _kt(notif.get("title", "Replin")))
            .replace("__NOTIF_TEXT__", _kt(notif.get("text", "MCP server running")))
            .replace("__WS_PORT__", str(ANDROID_WS_PORT))
        )
        (d / "McpForegroundService.kt").write_text(kotlin, encoding="utf-8")
        (d / "AndroidManifest.snippet.xml").write_text(
            self._template("android_shell/AndroidManifest.snippet.xml", _DEFAULT_ANDROID_SNIPPET),
            encoding="utf-8",
        )
        (d / "INTEGRATION.md").write_text(
            _ANDROID_DOC.replace("__NAME__", manifest.name)
            .replace("__PACKAGE__", package)
            .replace("__CHANNEL_ID__", str(notif.get("channel_id")))
            .replace("__NOTIF_TEXT__", str(notif.get("text")))
            .replace("__WS_PORT__", str(ANDROID_WS_PORT)),
            encoding="utf-8",
        )

    def _bundle_ios_shell(self, manifest: ServerManifest, d: Path, payload: Any) -> None:
        self._write_json(d / "plugin.json", self._plugin_json(manifest, "ios_shell", payload))
        swift = (
            _SWIFT_BRIDGE.replace("__COMMAND__", _swift(manifest.command))
            .replace("__ARGS__", ", ".join(_swift(a) for a in manifest.args))
            .replace("__NAME__", _swift(manifest.name))
            .replace("__SCHEME__", _swift(URL_SCHEME))
            .replace("__CPU__", str(profile_for("ios_shell").cpu_limit_seconds))
        )
        (d / "McpBridgeExtension.swift").write_text(swift, encoding="utf-8")
        (d / "Info.plist.snippet.xml").write_text(
            self._template("ios_shell/Info.plist.snippet.xml", _DEFAULT_IOS_SNIPPET),
            encoding="utf-8",
        )
        (d / "INTEGRATION.md").write_text(
            _IOS_DOC.replace("__NAME__", manifest.name).replace("__SCHEME__", URL_SCHEME),
            encoding="utf-8",
        )


_KOTLIN_SERVICE = """package __PACKAGE__

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/**
 * Foreground service that hosts the __NAME__ MCP server (generated by Replin).
 *
 * Android stops background processes aggressively. A foreground service with a persistent
 * notification (microphone type for audio tools) keeps the server alive; clients talk to it
 * over a WebSocket on port __WS_PORT__ (bridge: see replin.bridge.WebSocketBridge).
 */
class McpForegroundService : Service() {
    private var process: Process? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        createChannel()
        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
        startServer()
        return START_STICKY
    }

    private fun startServer() {
        if (process?.isAlive == true) return
        // TODO: unpack the Replin payload archive (payload/*.zip) into filesDir and point
        // COMMAND at its launcher. The payload's launcher runs the MCP server over stdio.
        val command = listOf(COMMAND) + ARGS
        process = ProcessBuilder(command).redirectErrorStream(false).start()
        // TODO: bridge process stdin/stdout to a WebSocket server on 0.0.0.0:WS_PORT
        // (one JSON-RPC message per text frame, newline-delimited on the process side).
    }

    override fun onDestroy() {
        process?.destroy()
        process = null
        super.onDestroy()
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(CHANNEL_ID, CHANNEL_NAME, NotificationManager.IMPORTANCE_LOW)
            getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
        }
    }

    private fun buildNotification(): Notification {
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        return builder
            .setContentTitle(NOTIFICATION_TITLE)
            .setContentText(NOTIFICATION_TEXT)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setOngoing(true)
            .build()
    }

    companion object {
        const val WS_PORT = __WS_PORT__
        private const val NOTIFICATION_ID = 4242
        private const val CHANNEL_ID = __CHANNEL_ID__
        private const val CHANNEL_NAME = __CHANNEL_NAME__
        private const val NOTIFICATION_TITLE = __NOTIF_TITLE__
        private const val NOTIFICATION_TEXT = __NOTIF_TEXT__
        private const val NAME = __NAME__
        private const val COMMAND = __COMMAND__
        private val ARGS = listOf<String>(__ARGS__)
    }
}
"""

_SWIFT_BRIDGE = """import Foundation

/// Generated by Replin. Hosts the MCP server inside an iOS app extension and talks to the host
/// app through an App Group container, Darwin notifications and the __SCHEME__:// URL scheme.
///
/// Invoke a tool:  __SCHEME__://invoke?tool=<name>&args=<url-encoded JSON>&id=<request id>
///
/// iOS cannot spawn arbitrary child processes, so the real server must be linked in-process
/// (for example a Swift/Rust/Go port compiled into the extension). Replace the TODOs.
public final class McpBridgeExtension: NSObject {
    public static let serverName = __NAME__
    public static let command = __COMMAND__
    public static let arguments: [String] = [__ARGS__]
    public static let urlScheme = __SCHEME__

    /// Background CPU budget (seconds) before iOS suspends or kills the process.
    public static let backgroundCpuSeconds = __CPU__

    /// Replace with your App Group identifier (also add it to both targets' entitlements).
    public static let appGroup = "group.com.example.replin"
    public static let requestNotification = "com.replin.mcp.request"
    public static let responseNotification = "com.replin.mcp.response"

    private var observing = false
    private var suspended = false

    public func start() {
        guard !observing else { return }
        observing = true
        registerObserver()
        // TODO: start the in-process MCP server here.
    }

    public func stop() {
        guard observing else { return }
        observing = false
        CFNotificationCenterRemoveEveryObserver(
            CFNotificationCenterGetDarwinNotifyCenter(),
            Unmanaged.passUnretained(self).toOpaque())
    }

    // MARK: Suspension rules (call from your app delegate / scene lifecycle)

    /// Call from applicationDidEnterBackground. The audio background mode (UIBackgroundModes: audio)
    /// keeps recording alive; everything else gets about backgroundCpuSeconds of CPU.
    public func prepareForSuspension() {
        suspended = true
        // TODO: flush pending replies to outbox/, stop long-running tools, persist their state,
        // and deactivate the audio session unless a recording is in progress.
    }

    /// Call from applicationWillEnterForeground / when the audio session interruption ends.
    public func resume() {
        guard suspended else { return }
        suspended = false
        if observing { registerObserver() }
        // TODO: re-activate the audio session, then replay requests left in inbox/.
        processInbox()
    }

    // MARK: URL scheme

    /// Handle  __SCHEME__://invoke?tool=...&args=...  (call from application(_:open:options:)).
    @discardableResult
    public func handle(url: URL) -> Bool {
        guard url.scheme == Self.urlScheme, url.host == "invoke",
              let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems,
              let tool = items.first(where: { $0.name == "tool" })?.value
        else { return false }
        let args = items.first(where: { $0.name == "args" })?.value ?? "{}"
        let id = items.first(where: { $0.name == "id" })?.value ?? UUID().uuidString
        let body = "{\\"jsonrpc\\":\\"2.0\\",\\"id\\":\\"" + id + "\\",\\"method\\":\\"tools/call\\",\\"params\\":{\\"name\\":\\"" + tool + "\\",\\"arguments\\":" + args + "}}"
        guard let inbox = containerURL?.appendingPathComponent("inbox") else { return false }
        try? FileManager.default.createDirectory(at: inbox, withIntermediateDirectories: true)
        try? body.data(using: .utf8)?.write(to: inbox.appendingPathComponent(id + ".json"), options: .atomic)
        processInbox()
        return true
    }

    // MARK: App Group plumbing

    private func registerObserver() {
        let center = CFNotificationCenterGetDarwinNotifyCenter()
        let observer = Unmanaged.passUnretained(self).toOpaque()
        CFNotificationCenterRemoveEveryObserver(center, observer)
        CFNotificationCenterAddObserver(
            center, observer,
            { _, observer, _, _, _ in
                guard let observer = observer else { return }
                let me = Unmanaged<McpBridgeExtension>.fromOpaque(observer).takeUnretainedValue()
                me.processInbox()
            },
            McpBridgeExtension.requestNotification as CFString,
            nil, .deliverImmediately)
    }

    private var containerURL: URL? {
        FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: Self.appGroup)
    }

    private func processInbox() {
        guard let inbox = containerURL?.appendingPathComponent("inbox") else { return }
        let files = (try? FileManager.default.contentsOfDirectory(at: inbox, includingPropertiesForKeys: nil)) ?? []
        for file in files.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            guard let request = try? Data(contentsOf: file) else { continue }
            // TODO: feed 'request' (one JSON-RPC message) to the MCP server and collect the reply.
            let reply = request
            respond(reply, named: file.lastPathComponent)
            try? FileManager.default.removeItem(at: file)
        }
    }

    private func respond(_ data: Data, named name: String) {
        guard let outbox = containerURL?.appendingPathComponent("outbox") else { return }
        try? FileManager.default.createDirectory(at: outbox, withIntermediateDirectories: true)
        try? data.write(to: outbox.appendingPathComponent(name), options: .atomic)
        CFNotificationCenterPostNotification(
            CFNotificationCenterGetDarwinNotifyCenter(),
            CFNotificationName(Self.responseNotification as CFString), nil, nil, true)
    }
}
"""

_ANDROID_DOC = """# Integrating __NAME__ on Android

Generated by Replin. Files in this folder:

- plugin.json - target-specific tool schemas, permissions and the injected sandbox profile
- McpForegroundService.kt - foreground-service stub (package __PACKAGE__)
- AndroidManifest.snippet.xml - permissions and service declaration
- payload/ - (only when built with a payload) zip with the server and a launcher

## Steps

1. Copy McpForegroundService.kt into your app module (adjust the package if needed).
2. Merge AndroidManifest.snippet.xml into your AndroidManifest.xml.
3. Request RECORD_AUDIO and POST_NOTIFICATIONS at runtime before starting the service.
4. Start it with ContextCompat.startForegroundService(...).
5. Unpack payload/*.zip into filesDir and launch launcher.py / launcher.sh from the service.
6. Connect your MCP client to ws://127.0.0.1:__WS_PORT__ (the bridge listens on 0.0.0.0:__WS_PORT__).

## Sandbox notes

The service shows a persistent notification (channel id __CHANNEL_ID__, text "__NOTIF_TEXT__").
Android may otherwise stop background work at any time. Declare
foregroundServiceType=microphone for audio tools (Android 14+ also needs
FOREGROUND_SERVICE_MICROPHONE). The WebSocket has no authentication, so keep it on loopback
unless you add your own.
"""

_IOS_DOC = """# Integrating __NAME__ on iOS

Generated by Replin. Files in this folder:

- plugin.json - target-specific tool schemas, permissions and the injected sandbox profile
- McpBridgeExtension.swift - App Group + URL scheme bridge stub with suspend/resume hooks
- Info.plist.snippet.xml - UIBackgroundModes, URL scheme and microphone usage description
- payload/ - (only when built with a payload) zip with the server and a launcher

## Steps

1. Add an App Extension target and drop McpBridgeExtension.swift into it.
2. Enable the same App Group capability on the host app and the extension; update
   McpBridgeExtension.appGroup.
3. Merge Info.plist.snippet.xml into the host app Info.plist (audio background mode, URL scheme).
4. Link an in-process build of the server (iOS forbids spawning child processes).
5. Invoke tools with __SCHEME__://invoke?tool=<name>&args=<url-encoded JSON>&id=<id>; replies
   appear in the App Group outbox/ folder and a Darwin notification is posted.
6. Call prepareForSuspension() and resume() from your lifecycle callbacks.

## Suspension rules

- Background CPU is capped at roughly 30 seconds.
- Recording tools stay alive only with the audio background mode and an active audio session.
- On resume: re-register Darwin observers, replay the inbox, re-activate the audio session.
"""
