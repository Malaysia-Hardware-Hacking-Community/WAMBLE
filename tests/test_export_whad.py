"""WHAD profile conversion, format detection, and value diffs."""

from wamble.export import (
    detect_profile_format,
    diff_trees,
    properties_bitmask,
    wamble_to_whad,
    whad_to_wamble,
)

BAT = "0000180f-0000-1000-8000-00805f9b34fb"
LVL = "00002a19-0000-1000-8000-00805f9b34fb"


def _wamble_tree(value_hex=None):
    char = {
        "uuid": LVL,
        "short": "2a19",
        "name": "Battery Level",
        "handle": 18,
        "properties": ["read", "notify"],
        "descriptors": [
            {
                "uuid": "00002902-0000-1000-8000-00805f9b34fb",
                "short": "2902",
                "name": "",
                "handle": 19,
            }
        ],
    }
    if value_hex is not None:
        char["value_hex"] = value_hex
        char["descriptors"][0]["value_hex"] = "0000"
    return {
        "format": "wamble",
        "device": {"name": "HR", "address": "AA:BB:CC:DD:EE:FF"},
        "services": [
            {
                "uuid": BAT,
                "short": "180f",
                "name": "Battery Service",
                "handle": 16,
                "characteristics": [char],
            }
        ],
    }


def test_properties_bitmask_read_notify():
    assert properties_bitmask(["read", "notify"]) == 0x12


def test_wamble_to_whad_schema():
    whad = wamble_to_whad(_wamble_tree("64"))
    assert "devinfo" in whad
    assert whad["devinfo"]["bd_addr"] == "AA:BB:CC:DD:EE:FF"
    assert whad["devinfo"]["adv_data"] == ""
    assert whad["devinfo"]["scan_rsp"] == ""
    svc = whad["services"][0]
    assert svc["uuid"] == "180F"
    assert svc["type_uuid"] == "2800"
    assert svc["start_handle"] == 16
    char = svc["characteristics"][0]
    assert char["uuid"] == "2803"
    assert char["properties"] == 0x12
    assert char["security"] == 0
    assert char["value"]["uuid"] == "2A19"
    assert char["value"]["data"] == "64"
    assert char["descriptors"][0]["uuid"] == "2902"


def test_detect_and_round_trip():
    whad = wamble_to_whad(_wamble_tree("64"))
    assert detect_profile_format(whad) == "whad"
    back = whad_to_wamble(whad)
    assert back["services"][0]["characteristics"][0]["value_hex"] == "64"


def test_diff_compares_values_when_present():
    old = _wamble_tree("64")
    new = _wamble_tree("65")
    diff = diff_trees(old, new)
    assert diff["values_changed"]
    assert diff["values_changed"][0]["from"] == "64"
    assert diff["values_changed"][0]["to"] == "65"
