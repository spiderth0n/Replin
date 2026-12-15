"""Detect which plugin targets make sense for the machine Replin is running on.

Every external call is guarded: missing tools, non-zero exits, timeouts and odd output never raise;
they simply mean "nothing detected". Falls back to 'generic_mcp' when nothing else is found.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TIMEOUT = 5.0

Runner = Callable[[list[str], float], "str | None"]
Which = Callable[[str], "str | None"]

# Android ABI -> pip platform tag used when vendoring wheels.
ABI_TO_PIP_PLATFORM = {
    "arm64-v8a": "manylinux2014_aarch64",
    "armeabi-v7a": "manylinux2014_armv7l",
    "x86_64": "manylinux2014_x86_64",
    "x86": "manylinux2014_i686",
}


@dataclass
class DetectedTarget:
    """One bundle target that looks useful here, with the evidence for it."""

    target: str
    reason: str
    devices: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"target": self.target, "reason": self.reason, "devices": self.devices}


def run_command(argv: list[str], timeout: float = TIMEOUT) -> str | None:
    """Run a command; return stdout, or None on any failure (missing binary, timeout, rc != 0)."""
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, errors="replace", timeout=timeout
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def host_info() -> dict[str, str]:
    """Desktop OS facts (platform.system() etc.)."""
    return {
        "os": platform.system() or "Unknown",
        "release": platform.release(),
        "machine": platform.machine(),
    }


def claude_config_candidates(
    system: str, home: Path, env: dict[str, str] | None = None
) -> list[Path]:
    """Known Claude Desktop config locations for an OS."""
    env = env if env is not None else dict(os.environ)
    if system == "Darwin":
        return [home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"]
    if system == "Windows":
        appdata = Path(env.get("APPDATA") or home / "AppData" / "Roaming")
        return [appdata / "Claude" / "claude_desktop_config.json"]
    return [home / ".config" / "Claude" / "claude_desktop_config.json"]


def find_claude_desktop(system: str, home: Path, env: dict[str, str] | None = None) -> Path | None:
    """Return the Claude Desktop config path if it (or the app) appears to be installed."""
    for config in claude_config_candidates(system, home, env):
        if config.is_file() or config.parent.is_dir():
            return config
    if system == "Darwin":
        for app in (Path("/Applications/Claude.app"), home / "Applications" / "Claude.app"):
            if app.exists():
                return claude_config_candidates(system, home, env)[0]
    return None


def parse_adb_devices(text: str) -> list[dict[str, str]]:
    """Parse the output of 'adb devices -l'."""
    devices: list[dict[str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("List of devices", "*")):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        info = {"serial": parts[0], "state": parts[1]}
        for token in parts[2:]:
            if ":" in token:
                key, _, value = token.partition(":")
                info[key] = value
        devices.append(info)
    return devices


def detect_android(which: Which, run: Runner) -> DetectedTarget | None:
    adb = which("adb")
    if not adb:
        return None
    out = run([adb, "devices", "-l"], TIMEOUT)
    if not out:
        return None
    devices: list[dict[str, Any]] = []
    for dev in parse_adb_devices(out):
        if dev["state"] != "device":  # skip offline / unauthorized
            continue
        abi = (
            run([adb, "-s", dev["serial"], "shell", "getprop", "ro.product.cpu.abi"], TIMEOUT) or ""
        ).strip()
        dev["abi"] = abi
        dev["pip_platform"] = ABI_TO_PIP_PLATFORM.get(abi, "")
        devices.append(dev)
    if not devices:
        return None
    labels = ", ".join(
        f"{d.get('model') or d['serial']} ({d['abi'] or 'abi unknown'})" for d in devices
    )
    return DetectedTarget(
        "android_shell", f"{len(devices)} Android device(s) connected via adb: {labels}", devices
    )


def _devicectl_devices(xcrun: str, run: Runner) -> list[dict[str, Any]]:
    fd, tmp = tempfile.mkstemp(suffix=".json", prefix="replin-devicectl-")
    os.close(fd)
    try:
        if run([xcrun, "devicectl", "list", "devices", "--json-output", tmp], 15.0) is None:
            return []
        data = json.loads(Path(tmp).read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return []
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    devices: list[dict[str, Any]] = []
    for item in (data.get("result") or {}).get("devices", []) or []:
        try:
            hw = item.get("hardwareProperties") or {}
            conn = item.get("connectionProperties") or {}
            props = item.get("deviceProperties") or {}
            if hw.get("platform") not in (None, "iOS"):
                continue
            if conn.get("tunnelState") in ("unavailable", "disconnected"):
                continue
            devices.append(
                {
                    "serial": hw.get("udid") or item.get("identifier", ""),
                    "model": props.get("name") or hw.get("marketingName", ""),
                    "state": conn.get("tunnelState", "connected"),
                }
            )
        except AttributeError:
            continue
    return devices


def detect_ios(which: Which, run: Runner) -> DetectedTarget | None:
    devices: list[dict[str, Any]] = []
    xcrun = which("xcrun")
    if xcrun:
        devices = _devicectl_devices(xcrun, run)
    if not devices:
        idevice_id = which("idevice_id")
        if idevice_id:
            out = run([idevice_id, "-l"], TIMEOUT) or ""
            for line in out.splitlines():
                udid = line.strip().split(" ")[0]
                if udid:
                    devices.append({"serial": udid, "model": "", "state": "connected"})
    if not devices:
        return None
    labels = ", ".join(d.get("model") or d["serial"] for d in devices)
    return DetectedTarget("ios_shell", f"{len(devices)} iOS device(s) connected: {labels}", devices)


def detect_targets(
    system: str | None = None,
    home: Path | None = None,
    env: dict[str, str] | None = None,
    which: Which | None = None,
    run: Runner | None = None,
) -> list[DetectedTarget]:
    """Detect plugin targets for this machine; always returns at least 'generic_mcp'."""
    system = system or platform.system()
    home = Path(home) if home else Path.home()
    which = which or shutil.which
    run = run or run_command

    found: list[DetectedTarget] = []
    for detector in (detect_android, detect_ios):
        try:
            result = detector(which, run)
        except Exception:  # detection must never take the CLI down
            result = None
        if result:
            found.append(result)

    config = find_claude_desktop(system, home, env)
    if config:
        found.append(
            DetectedTarget("claude_desktop", f"Claude Desktop found on {system} ({config})")
        )
    if not found:
        found.append(
            DetectedTarget(
                "generic_mcp",
                f"no Claude Desktop or mobile device detected on {system}; "
                "falling back to a generic mcpServers config",
            )
        )
    return found
