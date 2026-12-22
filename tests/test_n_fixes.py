"""Regression tests for PR #3 bugfixes that do not need Bluetooth hardware."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from wamble.doctor import probe_adapter
from wamble.enum import _cacheable_advertised_name
from wamble.exploits.replay import load_commands
from wamble.export import convert_tree, diff_is_empty, diff_trees, wamble_to_whad
from wamble.gatt_shell import SessionLog, consume_escape_sequence
from wamble.interactive import _dispatch
from wamble.report import build_report, identity_from_scan_record, render_markdown


def test_cacheable_advertised_name_rejects_address_fallback():
    assert _cacheable_advertised_name("AA:BB:CC:DD:EE:FF", "AA:BB:CC:DD:EE:FF") == ""
    assert (
        _cacheable_advertised_name(
            "11111111-2222-3333-4444-555555555555",
            "11111111-2222-3333-4444-555555555555",
        )
        == ""
    )
    assert _cacheable_advertised_name("Lamp", "AA:BB:CC:DD:EE:FF") == "Lamp"


def test_identity_from_scan_record(tmp_path):
    scans = tmp_path / "scans"
    scans.mkdir()
    payload = {
        "devices": [
            {
                "address": "AA:BB",
                "name": "Lamp",
                "display": "Acme Lamp",
                "manufacturer_data": "0x0006: 01",
            }
        ]
    }
    (scans / "scan-1.json").write_text(json.dumps(payload), encoding="utf-8")
    assert identity_from_scan_record("AA:BB", "AA:BB", scans) == "Acme Lamp"


@pytest.mark.asyncio
async def test_build_report_reads_device_information(gatt_env, monkeypatch):
    async def fake_identity(_client):
        return "Acme Sensor"

    async def fake_harvest(_client):
        return {"read_ok": 0, "readable": 0, "sensitive": 0}

    async def fake_assess(_client, _target):
        return {"counts": {}, "findings": []}

    async def fake_tree(_client):
        return {"format": "wamble", "device": {}, "services": []}

    monkeypatch.setattr("wamble.report.read_identity", fake_identity)
    monkeypatch.setattr("wamble.report.harvest", fake_harvest)
    monkeypatch.setattr("wamble.report.assess", fake_assess)
    monkeypatch.setattr("wamble.report.build_tree_with_values", fake_tree)
    gatt_env.client.name = "Lamp"
    gatt_env.client.address = "AA:BB"
    report = await build_report(gatt_env.client, "Lamp")
    assert report["identity"] == "Acme Sensor"
    assert "Acme Sensor" in render_markdown(report)


def test_replay_load_commands_resolves_bare_filename(monkeypatch, tmp_path):
    captures = tmp_path / "caps"
    captures.mkdir()
    capture = captures / "led.json"
    capture.write_text(
        json.dumps({"commands": [{"action": "on", "packet_hex": "33 01 01"}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("WAMBLE_CAPTURES", str(captures))
    cmds = load_commands("led.json")
    assert cmds[0]["packet_hex"] == "33 01 01"


@pytest.mark.asyncio
async def test_dispatch_invalid_command_returns_error(gatt_env):
    args = SimpleNamespace(connect_timeout=1)
    assert await _dispatch(gatt_env.client, ["nope"], {}, args) == "error"


@pytest.mark.asyncio
async def test_dispatch_missing_read_returns_error(gatt_env):
    args = SimpleNamespace(connect_timeout=1)
    assert await _dispatch(gatt_env.client, ["read", "ffff"], {}, args) == "error"


@pytest.mark.asyncio
async def test_batch_dispatch_error_is_failure(gatt_env):
    from wamble.batch import _run_batch_command

    args = SimpleNamespace(connect_timeout=1)
    outcome = await _run_batch_command(
        "read",
        ["read", "ffff"],
        ["read", "ffff"],
        {},
        gatt_env.client,
        {},
        args,
    )
    assert outcome == "error"


def test_whad_short_uuids_diff_cleanly_against_wamble():
    wamble = {
        "format": "wamble",
        "device": {"name": "HR", "address": "AA"},
        "services": [
            {
                "uuid": "0000180f-0000-1000-8000-00805f9b34fb",
                "characteristics": [
                    {
                        "uuid": "00002a19-0000-1000-8000-00805f9b34fb",
                        "handle": 18,
                        "properties": ["read", "notify"],
                        "descriptors": [],
                    }
                ],
            }
        ],
    }
    whad = wamble_to_whad(wamble)
    assert diff_is_empty(diff_trees(wamble, whad))


def test_whad_round_trip_diff_is_platform_independent(monkeypatch):
    wamble = {
        "format": "wamble",
        "device": {"name": "HR", "address": "AA"},
        "services": [
            {
                "uuid": "0000180f-0000-1000-8000-00805f9b34fb",
                "handle": 16,
                "characteristics": [
                    {
                        "uuid": "00002a19-0000-1000-8000-00805f9b34fb",
                        "handle": 18,
                        "properties": ["read", "notify"],
                        "descriptors": [],
                    }
                ],
            }
        ],
    }
    monkeypatch.setattr("wamble.export.sys.platform", "darwin")
    assert diff_is_empty(diff_trees(wamble, wamble_to_whad(wamble)))
    monkeypatch.setattr("wamble.export.sys.platform", "win32")
    assert diff_is_empty(diff_trees(wamble, wamble_to_whad(wamble)))


def test_diff_sorts_mixed_none_and_int_handles():
    svc = "0000180f-0000-1000-8000-00805f9b34fb"
    char = "00002a19-0000-1000-8000-00805f9b34fb"
    desc = "00002902-0000-1000-8000-00805f9b34fb"
    old = {
        "format": "wamble",
        "services": [
            {
                "uuid": svc,
                "characteristics": [
                    {
                        "uuid": char,
                        "handle": None,
                        "properties": ["read"],
                        "descriptors": [{"uuid": desc, "handle": None}],
                    },
                    {
                        "uuid": char,
                        "handle": 28,
                        "properties": ["read"],
                        "descriptors": [{"uuid": desc, "handle": 29}],
                    },
                ],
            }
        ],
    }
    new = {
        "format": "wamble",
        "services": [
            {
                "uuid": svc,
                "characteristics": [
                    {
                        "uuid": char,
                        "handle": 18,
                        "properties": ["read"],
                        "descriptors": [{"uuid": desc, "handle": 19}],
                    }
                ],
            }
        ],
    }
    diff = diff_trees(old, new)
    assert diff["characteristics_removed"]
    assert diff["descriptors_removed"]


def test_duplicate_characteristic_uuids_do_not_collapse():
    svc = "0000180f-0000-1000-8000-00805f9b34fb"
    char = "00002a19-0000-1000-8000-00805f9b34fb"
    tree = {
        "format": "wamble",
        "services": [
            {
                "uuid": svc,
                "characteristics": [
                    {"uuid": char, "handle": 18, "properties": ["read"], "descriptors": []},
                    {"uuid": char, "handle": 28, "properties": ["read"], "descriptors": []},
                ],
            }
        ],
    }
    other = {
        "format": "wamble",
        "services": [
            {
                "uuid": svc,
                "characteristics": [
                    {"uuid": char, "handle": 18, "properties": ["read"], "descriptors": []},
                ],
            }
        ],
    }
    diff = diff_trees(tree, other)
    assert diff["characteristics_removed"]


def test_convert_round_trip_preserves_battery_uuid():
    wamble = json.loads(
        (Path(__file__).resolve().parent / "fixtures" / "wamble-export.json").read_text(
            encoding="utf-8"
        )
    )
    whad = convert_tree(wamble, "whad")
    back = convert_tree(whad, "wamble")
    uuids = [c["uuid"] for s in back["services"] for c in s["characteristics"]]
    assert any(u.endswith(("2a19-0000-1000-8000-00805f9b34fb", "2a19")) for u in uuids)


def test_consume_escape_sequence_eats_arrow_keys():
    chars = iter(["[", "A"])
    consume_escape_sequence(lambda: next(chars, ""))
    leftover = list(chars)
    assert leftover == []


def test_session_log_records_attached_console(tmp_path):
    from rich.console import Console

    path = tmp_path / "session.log"
    log = SessionLog(path)
    with open(tmp_path / "out.txt", "w", encoding="utf-8") as handle:
        console = Console(file=handle, force_terminal=False)
        log.attach(console)
        console.print("hello transcript")
        log.close()
    text = path.read_text(encoding="utf-8")
    assert "hello transcript" in text


@pytest.mark.asyncio
async def test_probe_adapter_counts_unique_devices(monkeypatch):
    class FakeScanner:
        def __init__(self, detection_callback):
            self._cb = detection_callback

        async def __aenter__(self):
            device = SimpleNamespace(address="AA")
            self._cb(device, None)
            self._cb(device, None)
            self._cb(SimpleNamespace(address="BB"), None)
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr("bleak.BleakScanner", FakeScanner)
    result = await probe_adapter(timeout=0)
    assert result["ok"] is True
    assert result["devices"] == 2


def test_replay_authorized_gate_still_present():
    source = Path(__file__).resolve().parent.parent / "src" / "wamble" / "exploits" / "replay.py"
    text = source.read_text(encoding="utf-8")
    assert "if not args.authorized:" in text
    assert "resolve_capture" in text


def test_macos_whad_addr_type_is_not_hardcoded_random(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    tree = {
        "format": "wamble",
        "device": {"name": "HR", "address": "UUID"},
        "services": [],
    }
    whad = wamble_to_whad(tree)
    assert whad["devinfo"]["addr_type"] is None
