"""Bluetooth-unavailable errors must exit cleanly with an OS-specific hint."""

import pytest

from wamble.common import (
    bluetooth_unavailable_hint,
    is_bluetooth_unavailable,
    report_bluetooth_unavailable,
)


class FakeUnavailable(Exception):
    """Stand-in when the real bleak type is awkward to construct in a test."""


def test_recognises_bleak_not_available_error():
    from bleak.exc import BleakBluetoothNotAvailableError, BleakBluetoothNotAvailableReason

    exc = BleakBluetoothNotAvailableError("radio off", BleakBluetoothNotAvailableReason.POWERED_OFF)
    assert is_bluetooth_unavailable(exc) is True


def test_recognises_older_adapter_messages():
    assert is_bluetooth_unavailable(RuntimeError("Bluetooth device is turned off")) is True
    assert is_bluetooth_unavailable(RuntimeError("connection timed out")) is False


def test_hint_is_os_specific():
    assert "Privacy & Security" in bluetooth_unavailable_hint("darwin")
    assert "Bluetooth & devices" in bluetooth_unavailable_hint("win32")
    assert "adapter" in bluetooth_unavailable_hint("linux")


def test_report_exits_with_code_1(capsys):
    with pytest.raises(SystemExit) as caught:
        report_bluetooth_unavailable(RuntimeError("radio off"))
    assert caught.value.code == 1
    err = capsys.readouterr()
    assert "Bluetooth is unavailable" in (err.out + err.err)
