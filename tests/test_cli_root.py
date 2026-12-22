"""Tests for the root ``wamble`` dispatcher."""

import sys

from wamble import cli


def test_root_help(capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["wamble", "--help"])
    cli.main(["--help"])
    out = capsys.readouterr().out
    assert "wamble doctor" in out
    assert "wamble analyze" in out
    assert "wamble exploit" in out


def test_unknown_command_exits(monkeypatch):
    try:
        cli.main(["not-a-tool"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("unknown command should exit 2")


def test_exploit_help_does_not_connect(capsys):
    cli.main(["exploit", "--help"])
    out = capsys.readouterr().out
    assert "led" in out
    assert "fuzz" in out


def test_tool_aliases_cover_console_scripts():
    expected = {
        "scan",
        "watch",
        "enum",
        "gatt",
        "find",
        "battery",
        "device-info",
        "mtu",
        "params",
        "ctf",
        "export",
        "bench",
        "range",
        "pair",
        "batch",
        "profile",
        "adv-log",
        "notify-log",
        "targets",
        "report",
        "analyze",
    }
    assert expected <= set(cli._TOOL_ALIASES)


def test_exploit_dispatch_preserves_authorized_flag(monkeypatch):
    seen = {}

    class FakeMod:
        async def main(self):
            seen["argv"] = list(sys.argv)

    def fake_run(fn, stopped="Cancelled."):
        import asyncio

        asyncio.run(fn())

    monkeypatch.setattr(cli, "_run", fake_run)
    import importlib

    monkeypatch.setattr(importlib, "import_module", lambda name: FakeMod())
    cli._dispatch_exploit(["led", "Device", "--authorized", "--demo"])
    assert seen["argv"][-2:] == ["--authorized", "--demo"]
    assert "--authorized" in seen["argv"]
