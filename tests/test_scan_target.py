"""Preferred scan-picker targets and JSON address metadata."""

from types import SimpleNamespace

from wamble.common import preferred_scan_target, scan_address_kind
from wamble.scan import build_device_record


def _adv():
    return SimpleNamespace(
        local_name=None,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        rssi=-55,
    )


def test_address_kind_macos_is_corebluetooth_uuid():
    assert scan_address_kind("darwin") == "corebluetooth-uuid"
    assert scan_address_kind("win32") == "mac"
    assert scan_address_kind("linux") == "mac"


def test_device_record_includes_os_and_address_kind():
    rec = build_device_record("AA:BB", SimpleNamespace(name="Acme", address="AA:BB"), _adv())
    assert rec["os"]
    assert rec["address_kind"] in {"mac", "corebluetooth-uuid"}


def test_unique_advertised_name_is_preferred_over_address():
    rows = [
        {"address": "UUID-1", "name": "Heart Monitor", "local_name": "Heart Monitor"},
        {"address": "UUID-2", "name": "Other", "local_name": "Other"},
    ]
    assert preferred_scan_target(rows[0], rows, {}) == "Heart Monitor"


def test_duplicate_advertised_name_falls_back_to_address():
    rows = [
        {"address": "UUID-1", "name": "Ticker", "local_name": "Ticker"},
        {"address": "UUID-2", "name": "Ticker", "local_name": "Ticker"},
    ]
    assert preferred_scan_target(rows[0], rows, {}) == "UUID-1"


def test_saved_alias_wins_when_unique():
    rows = [
        {"address": "UUID-1", "name": "GBK_H619A", "local_name": "GBK_H619A"},
        {"address": "UUID-2", "name": "Other", "local_name": "Other"},
    ]
    assert preferred_scan_target(rows[0], rows, {"led": "GBK_H619A"}) == "@led"


def test_unnamed_device_falls_back_to_address():
    rows = [{"address": "UUID-1", "name": "(unnamed)", "local_name": None}]
    assert preferred_scan_target(rows[0], rows, {}) == "UUID-1"
