"""Per-user captures path and WAMBLE_CAPTURES override."""

from wamble.common import bundled_captures_path, capture_search_dirs, captures_path
from wamble.exploits.common import resolve_capture, save_capture


def test_captures_override(monkeypatch, tmp_path):
    monkeypatch.setenv("WAMBLE_CAPTURES", str(tmp_path / "caps"))
    assert captures_path() == tmp_path / "caps"


def test_search_dirs_include_legacy_bundle(monkeypatch, tmp_path):
    monkeypatch.setenv("WAMBLE_CAPTURES", str(tmp_path / "caps"))
    dirs = capture_search_dirs()
    assert dirs[0] == tmp_path / "caps"
    assert bundled_captures_path() in dirs


def test_save_and_resolve_capture(monkeypatch, tmp_path):
    monkeypatch.setenv("WAMBLE_CAPTURES", str(tmp_path / "caps"))
    path = save_capture("unit", {"ok": True})
    assert path.parent == tmp_path / "caps"
    assert resolve_capture(path.name) == path


def test_resolve_legacy_bundled_capture(monkeypatch, tmp_path):
    monkeypatch.setenv("WAMBLE_CAPTURES", str(tmp_path / "caps"))
    bundled = bundled_captures_path()
    bundled.mkdir(parents=True, exist_ok=True)
    legacy = bundled / "legacy-unit.json"
    legacy.write_text("{}", encoding="utf-8")
    try:
        assert resolve_capture("legacy-unit.json") == legacy
    finally:
        legacy.unlink(missing_ok=True)
        if bundled.is_dir() and not any(bundled.iterdir()):
            bundled.rmdir()
