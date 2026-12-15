import json
import platform
import sys
from pathlib import Path

from replin import detect
from replin.detect import (
    DetectedTarget,
    detect_android,
    detect_ios,
    detect_targets,
    parse_adb_devices,
    run_command,
)

ADB_OUTPUT = """List of devices attached
R58M123ABC             device usb:1-1 product:panther model:Pixel_7 device:panther transport_id:1
emulator-5554          unauthorized transport_id:2
"""


def fake_run(table: dict[tuple, str | None]):
    calls: list[list[str]] = []

    def run(argv: list[str], timeout: float) -> str | None:
        calls.append(argv)
        assert timeout > 0
        return table.get(tuple(argv))

    run.calls = calls  # type: ignore[attr-defined]
    return run


def only(*names: str):
    return lambda n: n if n in names else None


def test_parse_adb_devices():
    devices = parse_adb_devices(ADB_OUTPUT)
    assert [d["serial"] for d in devices] == ["R58M123ABC", "emulator-5554"]
    assert devices[0]["model"] == "Pixel_7" and devices[0]["state"] == "device"
    assert devices[1]["state"] == "unauthorized"


def test_detect_android_with_abi():
    run = fake_run(
        {
            ("adb", "devices", "-l"): ADB_OUTPUT,
            ("adb", "-s", "R58M123ABC", "shell", "getprop", "ro.product.cpu.abi"): "arm64-v8a\n",
        }
    )
    found = detect_android(only("adb"), run)
    assert found and found.target == "android_shell"
    assert len(found.devices) == 1  # unauthorized emulator skipped
    assert found.devices[0]["abi"] == "arm64-v8a"
    assert found.devices[0]["pip_platform"] == "manylinux2014_aarch64"
    assert "Pixel_7" in found.reason and "arm64-v8a" in found.reason


def test_detect_android_missing_or_failing():
    assert detect_android(only(), fake_run({})) is None  # adb not installed
    assert detect_android(only("adb"), fake_run({})) is None  # adb fails / times out
    empty = fake_run({("adb", "devices", "-l"): "List of devices attached\n\n"})
    assert detect_android(only("adb"), empty) is None


def _devicectl_run(payload: dict):
    def run(argv: list[str], timeout: float) -> str | None:
        if "devicectl" in argv:
            Path(argv[argv.index("--json-output") + 1]).write_text(json.dumps(payload))
            return ""
        return None

    return run


def test_detect_ios_devicectl():
    payload = {
        "result": {
            "devices": [
                {
                    "hardwareProperties": {"platform": "iOS", "udid": "U1"},
                    "deviceProperties": {"name": "Alice iPhone"},
                    "connectionProperties": {"tunnelState": "connected"},
                },
                {
                    "hardwareProperties": {"platform": "watchOS", "udid": "W1"},
                    "connectionProperties": {"tunnelState": "connected"},
                },
                {
                    "hardwareProperties": {"platform": "iOS", "udid": "U2"},
                    "deviceProperties": {"name": "Offline"},
                    "connectionProperties": {"tunnelState": "unavailable"},
                },
            ]
        }
    }
    found = detect_ios(only("xcrun"), _devicectl_run(payload))
    assert found and found.target == "ios_shell"
    assert [d["serial"] for d in found.devices] == ["U1"]
    assert "Alice iPhone" in found.reason


def test_detect_ios_idevice_id_fallback_and_missing():
    run = fake_run({("idevice_id", "-l"): "00008030-000A\n00008030-000B (USB)\n"})
    found = detect_ios(only("idevice_id"), run)
    assert found and [d["serial"] for d in found.devices] == ["00008030-000A", "00008030-000B"]
    assert detect_ios(only(), fake_run({})) is None
    # xcrun present but broken, no idevice_id
    assert detect_ios(only("xcrun"), fake_run({})) is None


def test_detect_targets_fallback_generic(tmp_path):
    result = detect_targets(system="Linux", home=tmp_path, env={}, which=only(), run=fake_run({}))
    assert [d.target for d in result] == ["generic_mcp"]
    assert "Linux" in result[0].reason


def test_detect_claude_desktop_per_os(tmp_path):
    cases = {
        "Linux": tmp_path / ".config" / "Claude",
        "Darwin": tmp_path / "Library" / "Application Support" / "Claude",
        "Windows": tmp_path / "AppData" / "Roaming" / "Claude",
    }
    for system, folder in cases.items():
        folder.mkdir(parents=True)
        result = detect_targets(
            system=system,
            home=tmp_path,
            env={"APPDATA": str(tmp_path / "AppData" / "Roaming")},
            which=only(),
            run=fake_run({}),
        )
        assert [d.target for d in result] == ["claude_desktop"], system
        assert system in result[0].reason


def test_detect_targets_combines_everything(tmp_path):
    (tmp_path / ".config" / "Claude").mkdir(parents=True)
    run = fake_run(
        {
            ("adb", "devices", "-l"): ADB_OUTPUT,
            ("adb", "-s", "R58M123ABC", "shell", "getprop", "ro.product.cpu.abi"): "arm64-v8a",
            ("idevice_id", "-l"): "UDID1\n",
        }
    )
    result = detect_targets(
        system="Linux", home=tmp_path, env={}, which=only("adb", "idevice_id"), run=run
    )
    assert [d.target for d in result] == ["android_shell", "ios_shell", "claude_desktop"]


def test_detect_never_crashes_when_runner_raises(tmp_path):
    def boom(argv, timeout):
        raise RuntimeError("kaboom")

    result = detect_targets(
        system="Linux", home=tmp_path, env={}, which=only("adb", "xcrun"), run=boom
    )
    assert [d.target for d in result] == ["generic_mcp"]


def test_run_command_is_guarded():
    assert run_command(["definitely-not-a-real-binary-xyz"]) is None
    assert run_command([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.3) is None
    assert run_command([sys.executable, "-c", "import sys; sys.exit(3)"]) is None
    assert run_command([sys.executable, "-c", "print('hi')"]).strip() == "hi"


def test_host_info_and_dataclass():
    assert detect.host_info()["os"] == (platform.system() or "Unknown")
    d = DetectedTarget("generic_mcp", "why")
    assert d.to_dict() == {"target": "generic_mcp", "reason": "why", "devices": []}
