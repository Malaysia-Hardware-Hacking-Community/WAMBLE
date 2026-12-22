"""Hardware-free tests for the Python TUI helpers."""

import os
import subprocess
import sys
from pathlib import Path

from wamble.tui import EXPLOIT_ITEMS, TOOLKIT_ITEMS, connection_flags, picker_rows

_ROOT = Path(__file__).resolve().parent.parent
_TUI = _ROOT / "src" / "wamble" / "tui.py"


def _module_env() -> dict[str, str]:
    env = os.environ.copy()
    src = str(_ROOT / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


# Every connecting command the TUI can launch with session ``--uncached`` flags.
_FLAG_HELP = (
    ("wamble.batch",),
    ("wamble.find",),
    ("wamble.profiles",),
    ("wamble.notify_log",),
    ("wamble.pair",),
    ("wamble.export",),
    ("wamble.params",),
    ("wamble.enum",),
    ("wamble.interactive",),
    ("wamble.battery",),
    ("wamble.device_info",),
    ("wamble.mtu",),
    ("wamble.bench",),
    ("wamble.report",),
    ("wamble.ctf",),
    ("wamble.exploits.led_unauth_control",),
    ("wamble.exploits.replay",),
    ("wamble.exploits.deface",),
    ("wamble.exploits.persistence_test", "arm"),
    ("wamble.exploits.gatt_fuzz",),
    ("wamble.exploits.notify_capture",),
    ("wamble.exploits.recon_dump",),
    ("wamble.exploits.posture_scan",),
)


def test_toolkit_covers_core_tools():
    keys = {key for _title, key in TOOLKIT_ITEMS}
    for needed in (
        "scan",
        "watch",
        "enum",
        "gatt",
        "find",
        "battery",
        "device_info",
        "mtu",
        "params",
        "export",
        "bench",
        "range",
        "pair",
        "batch",
        "profile",
        "adv_log",
        "notify_log",
        "targets",
        "analyze",
        "report",
        "doctor",
    ):
        assert needed in keys


def test_exploit_menu_keeps_gated_write_pocs():
    gated = {key for _title, key, is_gated in EXPLOIT_ITEMS if is_gated}
    assert gated == {"led", "replay", "persistence", "deface", "fuzz"}


def test_uncached_flag():
    assert connection_flags(True) == ["--uncached"]
    assert connection_flags(False) == []


def test_tui_forwards_uncached_only_to_commands_that_accept_it():
    source = _TUI.read_text(encoding="utf-8")
    assert "*flags" in source
    assert "*session.flags()" in source
    for command in _FLAG_HELP:
        completed = subprocess.run(
            [sys.executable, "-m", *command, "--help"],
            check=False,
            capture_output=True,
            text=True,
            env=_module_env(),
        )
        help_text = completed.stdout + completed.stderr
        assert completed.returncode == 0, help_text
        assert "--uncached" in help_text, command


def test_led_poc_accepts_uncached_without_changing_auth_gate():
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "wamble.exploits.led_unauth_control",
            "Device",
            "--demo",
            "--uncached",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=_module_env(),
    )
    output = completed.stdout + completed.stderr
    assert "unrecognized arguments" not in output
    assert "Refusing to transmit" in output
    assert "--authorized" in output


def test_picker_prefers_unique_name():
    records = [
        {"address": "AA", "name": "Lamp", "rssi": -40, "display": "Lamp"},
        {"address": "BB", "name": "Other", "rssi": -70, "display": "Other"},
    ]
    rows = picker_rows(records)
    assert rows[0][0] == "Lamp"
    assert rows[0][2] == "Lamp"
