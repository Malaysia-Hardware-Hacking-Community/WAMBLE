"""Markdown rendering for the read-only assessment report."""

from wamble.report import render_markdown


def test_render_markdown_includes_posture_and_services():
    report = {
        "device": {"name": "Lamp", "address": "AA:BB"},
        "address_kind": "mac",
        "identity": "Acme",
        "generated_at": "now",
        "posture": {
            "counts": {"read_ok": 1, "readable": 1, "writable": 0, "notifiable": 0},
            "findings": [{"severity": "LOW", "title": "Accepts connections", "detail": "ok"}],
        },
        "harvest": {"read_ok": 1, "readable": 1, "sensitive": 0},
        "export": {
            "services": [
                {
                    "uuid": "180f",
                    "short": "180f",
                    "name": "Battery",
                    "characteristics": [
                        {"uuid": "2a19", "short": "2a19", "handle": 3, "value_hex": "64"}
                    ],
                }
            ]
        },
    }
    text = render_markdown(report)
    assert "Lamp" in text
    assert "read-only" in text
    assert "2a19" in text
    assert "Accepts connections" in text
