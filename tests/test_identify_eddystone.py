"""Eddystone UID/TLM decoding and comprehensive company IDs."""

from types import SimpleNamespace

from wamble.identify import (
    company_name,
    eddystone_from_adv,
    parse_eddystone_tlm,
    parse_eddystone_uid,
)


def _adv(service_data):
    return SimpleNamespace(service_data=service_data, manufacturer_data={}, service_uuids=[])


def test_company_table_includes_common_and_extra_vendors():
    assert company_name(0x004C) == "Apple"
    assert company_name(0x0211) == "Telink Semiconductor Co. Ltd"
    assert company_name(0xFFFE) is None


def test_eddystone_uid_fields():
    namespace = bytes.fromhex("00112233445566778899")
    instance = bytes.fromhex("aabbccddeeff")
    data = bytes([0x00, 0xEE]) + namespace + instance
    frame = parse_eddystone_uid(data)
    assert frame["namespace"] == namespace.hex()
    assert frame["instance"] == instance.hex()
    assert frame["tx_power"] == -18
    adv = _adv({"feaa": data})
    assert eddystone_from_adv(adv)["type"] == "Eddystone-UID"


def test_eddystone_tlm_unencrypted():
    # version 0, 3000 mV, 25.0 C, adv_count 10, uptime 12.3 s
    data = bytes.fromhex("20000bb819000000000a0000007b")
    frame = parse_eddystone_tlm(data)
    assert frame["battery_mv"] == 3000
    assert frame["temperature_c"] == 25.0
    assert frame["adv_count"] == 10
    assert frame["uptime_s"] == 12.3
