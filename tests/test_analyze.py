"""Offline analyzer tests using fixture files only (no Bluetooth hardware)."""

import json
from pathlib import Path

from wamble.analyze import (
    analyze_file,
    detect_format,
    render_markdown,
    shannon_entropy,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_rejects_arbitrary_json_dicts(tmp_path):
    path = tmp_path / "notes.json"
    path.write_text('{"foo": 1, "bar": [2, 3]}', encoding="utf-8")
    try:
        detect_format(path)
    except ValueError as exc:
        assert "not a scan" in str(exc)
    else:
        raise AssertionError("arbitrary JSON must not be treated as a GATT export")


def test_markdown_output_creates_parent_directory(tmp_path, monkeypatch, capsys):
    import asyncio
    import sys

    from wamble.analyze import main

    out = tmp_path / "nested" / "report.md"
    monkeypatch.setattr(sys, "argv", ["analyze", str(FIXTURES / "adv-log.csv"), "-o", str(out)])
    asyncio.run(main())
    assert out.is_file()
    assert "read-only" in out.read_text(encoding="utf-8")
    capsys.readouterr()


def test_markdown_output_oserror_exits_nonzero(tmp_path, monkeypatch, capsys):
    import asyncio
    import sys

    import pytest

    from wamble.analyze import main

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    out = blocker / "report.md"
    monkeypatch.setattr(sys, "argv", ["analyze", str(FIXTURES / "adv-log.csv"), "-o", str(out)])
    with pytest.raises(SystemExit) as caught:
        asyncio.run(main())
    assert caught.value.code == 1
    err = capsys.readouterr()
    assert "Could not write" in (err.out + err.err)


def test_detects_fixture_formats():
    assert detect_format(FIXTURES / "adv-log.csv") == "adv-log"
    assert detect_format(FIXTURES / "notify-log.csv") == "notify-log"
    assert detect_format(FIXTURES / "scan.json") == "scan-json"
    assert detect_format(FIXTURES / "scan.ndjson") == "scan-ndjson"
    assert detect_format(FIXTURES / "wamble-export.json") == "wamble-export"
    assert detect_format(FIXTURES / "whad-profile.json") == "whad-profile"


def test_advertisement_analysis_rotation_and_rssi():
    report = analyze_file(FIXTURES / "adv-log.csv")
    assert report["kind"] == "advertisements"
    assert report["sightings"] == 4
    assert report["unique_addresses"] == 3
    assert report["unique_names"] == 2
    assert report["time_span"]["seconds"] == 3
    hints = report["rotation_hints"]
    assert any(h["kind"] == "name" and h["value"] == "Lamp" for h in hints)
    lamp = next(d for d in report["devices"] if d["address"].endswith("01"))
    assert lamp["rssi"]["min"] == -42
    assert lamp["rssi"]["max"] == -40
    assert "Apple" in " ".join(report["vendors"]) or any(
        "Apple" in name for name in report["vendors"]
    )


def test_scan_json_notes_macos_uuid_rotation():
    report = analyze_file(FIXTURES / "scan.json")
    assert report["unique_addresses"] == 2
    assert any("CoreBluetooth" in note for note in report["notes"])


def test_scan_ndjson_counts_devices():
    report = analyze_file(FIXTURES / "scan.ndjson")
    assert report["sightings"] == 2
    assert report["unique_addresses"] == 2


def test_notification_entropy_and_runs():
    report = analyze_file(FIXTURES / "notify-log.csv")
    char = report["characteristics"][0]
    assert char["count"] == 4
    assert char["length_min"] == 2
    assert char["distinct_payloads"] == 2
    assert char["longest_repeated_run"] == 2
    assert char["entropy_bits"] > 0
    assert shannon_entropy([b"\x00\x00"]) == 0.0


def test_gatt_snapshot_flags_sensitive_and_writable():
    report = analyze_file(FIXTURES / "wamble-export.json")
    counts = report["characteristic_counts"]
    assert counts["read"] == 3
    assert counts["notify"] == 1
    assert counts["write_without_response"] == 1
    assert report["writable_without_response"]
    assert report["sensitive_reads"]
    assert report["unauthenticated_reads"]


def test_whad_profile_normalizes_short_uuids():
    report = analyze_file(FIXTURES / "whad-profile.json")
    assert report["kind"] == "gatt"
    assert report["characteristic_counts"]["read"] == 1
    assert report["characteristic_counts"]["notify"] == 1


def test_markdown_mentions_read_only():
    report = analyze_file(FIXTURES / "adv-log.csv")
    text = render_markdown(report)
    assert "read-only" in text
    assert "Lamp" in text


def test_json_mode_writes_stdout(tmp_path, capsys, monkeypatch):
    import asyncio
    import sys

    from wamble.analyze import main

    monkeypatch.setattr(sys, "argv", ["analyze", str(FIXTURES / "notify-log.csv"), "--json"])
    asyncio.run(main())
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["kind"] == "notifications"
    assert captured.err == ""
