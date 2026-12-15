"""Sandbox profiles describing how a converted plugin is allowed to run per platform."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from .targets import normalize_target

URL_SCHEME = "replin"
ANDROID_WS_PORT = 18765
ANDROID_NOTIFICATION_CHANNEL_ID = "replin_mcp_service"
ANDROID_NOTIFICATION_TEXT = "MCP server running"
IOS_BACKGROUND_CPU_SECONDS = 30


@dataclass(frozen=True)
class SandboxProfile:
    """Runtime constraints for one platform."""

    name: str
    mode: str
    bridge: str = "stdio"
    permissions: tuple[str, ...] = ()
    cpu_limit_seconds: int | None = None
    background_modes: tuple[str, ...] = ()
    # Android: persistent foreground-service notification.
    foreground_notification: dict[str, Any] | None = None
    # iOS: how the system suspends and resumes the process.
    suspension: dict[str, Any] | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe dict (tuples become lists)."""
        return json.loads(json.dumps(asdict(self)))


PROFILES: dict[str, SandboxProfile] = {
    "android": SandboxProfile(
        name="android",
        mode="foreground_service",
        bridge=f"websocket://0.0.0.0:{ANDROID_WS_PORT}",
        permissions=(
            "android.permission.RECORD_AUDIO",
            "android.permission.FOREGROUND_SERVICE",
            "android.permission.FOREGROUND_SERVICE_MICROPHONE",
            "android.permission.POST_NOTIFICATIONS",
        ),
        foreground_notification={
            "channel_id": ANDROID_NOTIFICATION_CHANNEL_ID,
            "channel_name": "Replin MCP server",
            "title": "Replin",
            "text": ANDROID_NOTIFICATION_TEXT,
            "ongoing": True,
            "foreground_service_type": "microphone",
        },
        notes=(
            "Server runs inside a foreground service with a persistent notification.",
            "Microphone access requires foregroundServiceType=microphone.",
            "Clients reach the server over a WebSocket on port 18765.",
        ),
    ),
    "ios": SandboxProfile(
        name="ios",
        mode="app_extension_plus_daemon",
        bridge=f"app_group+url_scheme://{URL_SCHEME}",
        cpu_limit_seconds=IOS_BACKGROUND_CPU_SECONDS,
        background_modes=("audio",),
        suspension={
            "background_cpu_seconds": IOS_BACKGROUND_CPU_SECONDS,
            "background_modes": ["audio"],
            "on_suspend": [
                "flush in-flight JSON-RPC replies to the App Group outbox",
                "stop long-running tools; persist their state",
                "release the audio session unless a recording is active",
            ],
            "on_resume": [
                "re-register Darwin notification observers",
                "replay any requests left in the App Group inbox",
                "re-activate the audio session before resuming recording tools",
            ],
        },
        notes=(
            "iOS cannot spawn arbitrary child processes; run the server in an app extension.",
            "Background execution is capped at roughly 30 seconds of CPU time.",
            "The audio background mode keeps recording tools alive while the app is backgrounded.",
            "Invoke tools with replin://invoke?tool=<name>&args=<json>.",
        ),
    ),
    "desktop": SandboxProfile(
        name="desktop",
        mode="native_stdio",
        bridge="stdio",
        notes=("Server is spawned by the client over stdio with the user's privileges.",),
    ),
}

_TARGET_TO_PROFILE = {
    "android_shell": "android",
    "ios_shell": "ios",
    "claude_desktop": "desktop",
    "generic_mcp": "desktop",
    "grok": "desktop",
}


def profile_for(target: str) -> SandboxProfile:
    """Return the sandbox profile for a bundle target or platform name."""
    if target in PROFILES:
        return PROFILES[target]
    if target == "desktop":
        return PROFILES["desktop"]
    return PROFILES[_TARGET_TO_PROFILE[normalize_target(target)]]
