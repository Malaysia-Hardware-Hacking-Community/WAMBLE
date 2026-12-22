"""Hardware-free tests for the Python TUI helpers."""

from wamble.tui import EXPLOIT_ITEMS, TOOLKIT_ITEMS, connection_flags, picker_rows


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


def test_picker_prefers_unique_name():
    records = [
        {"address": "AA", "name": "Lamp", "rssi": -40, "display": "Lamp"},
        {"address": "BB", "name": "Other", "rssi": -70, "display": "Other"},
    ]
    rows = picker_rows(records)
    assert rows[0][0] == "Lamp"
    assert rows[0][2] == "Lamp"
