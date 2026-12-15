"""Optional device install helpers (Android via adb). Safe when adb or a device is missing."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .detect import Runner, Which, run_command

REMOTE_DIR = "/sdcard/Download"


@dataclass
class InstallResult:
    serial: str
    ok: bool
    message: str
    remote_path: str = ""


def adb_push(
    archive: Path,
    serial: str,
    adb: str = "adb",
    remote_dir: str = REMOTE_DIR,
    run: Runner | None = None,
    dry_run: bool = False,
) -> InstallResult:
    """Push a payload archive to one device with 'adb -s <serial> push'."""
    run = run or run_command
    remote = f"{remote_dir.rstrip('/')}/{archive.name}"
    if not archive.is_file():
        return InstallResult(serial, False, f"archive not found: {archive}", remote)
    if dry_run:
        return InstallResult(
            serial, True, f"dry run: adb -s {serial} push {archive} {remote}", remote
        )
    out = run([adb, "-s", serial, "push", str(archive), remote], 120.0)
    if out is None:
        return InstallResult(serial, False, "adb push failed or timed out", remote)
    return InstallResult(serial, True, f"pushed to {remote}", remote)


def install_android(
    archive: Path,
    devices: list[dict[str, Any]],
    which: Which | None = None,
    run: Runner | None = None,
    dry_run: bool = False,
    pusher: Callable[..., InstallResult] = adb_push,
) -> list[InstallResult]:
    """Push 'archive' to every given Android device; never raises."""
    adb = (which or shutil.which)("adb")
    if not adb:
        return [
            InstallResult(d.get("serial", "?"), False, "adb not found on PATH") for d in devices
        ]
    if not devices:
        return []
    results: list[InstallResult] = []
    for dev in devices:
        try:
            results.append(pusher(archive, dev["serial"], adb=adb, run=run, dry_run=dry_run))
        except Exception as exc:  # stub-safe
            results.append(InstallResult(dev.get("serial", "?"), False, f"error: {exc}"))
    return results
