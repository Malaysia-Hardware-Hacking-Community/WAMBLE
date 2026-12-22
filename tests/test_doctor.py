"""Hardware-free tests for ``wamble doctor``."""

from wamble.doctor import collect_static, render


def test_collect_static_has_required_fields():
    report = collect_static()
    for key in (
        "wamble",
        "os",
        "python",
        "bleak",
        "rich",
        "address_kind",
        "targets",
        "identities",
        "captures",
        "bluetooth_hint",
    ):
        assert report[key]
    assert report["address_kind"] in {"mac", "corebluetooth-uuid"}


def test_render_skipped_scan(capsys):
    report = collect_static()
    report["adapter"] = None
    render(report)
    out = capsys.readouterr().out
    assert "WAMBLE doctor" in out
    assert "skipped" in out
