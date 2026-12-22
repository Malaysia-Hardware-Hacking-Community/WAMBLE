"""Console-script entry points for WAMBLE.

Installing the project (``pip install .``) exposes each tool as a ``wamble-*``
command, so ``wamble-scan`` runs the same code as ``python -m wamble.scan``.
The root ``wamble`` command dispatches to those same tools, plus ``wamble tui``,
``wamble doctor``, ``wamble report``, ``wamble analyze``, and ``wamble exploit <name>``.

These thin wrappers only adapt each tool's asynchronous ``main()`` to a
synchronous console entry point and give Ctrl-C the same clean exit the tools
have when run as modules.

Each tool is imported lazily inside its wrapper so a single command starts up
without importing the others.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Coroutine
from typing import Any

from wamble.common import console

#: Root ``wamble <name>`` aliases mapped to the existing console wrappers.
_TOOL_ALIASES = {
    "scan": "scan",
    "watch": "watch",
    "enum": "enum",
    "gatt": "gatt",
    "interactive": "gatt",
    "find": "find",
    "battery": "battery",
    "device-info": "device_info",
    "device_info": "device_info",
    "mtu": "mtu",
    "params": "params",
    "ctf": "ctf",
    "export": "export",
    "bench": "bench",
    "range": "range_monitor",
    "pair": "pair",
    "batch": "batch",
    "profile": "profile",
    "adv-log": "adv_log",
    "adv_log": "adv_log",
    "notify-log": "notify_log",
    "notify_log": "notify_log",
    "targets": "targets",
    "report": "report",
    "analyze": "analyze",
}

#: ``wamble exploit <name>`` aliases. Write PoCs keep their own --authorized /
#: --execute gates; this dispatcher never strips or injects those flags.
_EXPLOIT_MODULES = {
    "recon": "wamble.exploits.recon_dump",
    "recon-dump": "wamble.exploits.recon_dump",
    "recon_dump": "wamble.exploits.recon_dump",
    "posture": "wamble.exploits.posture_scan",
    "posture-scan": "wamble.exploits.posture_scan",
    "posture_scan": "wamble.exploits.posture_scan",
    "led": "wamble.exploits.led_unauth_control",
    "led-unauth-control": "wamble.exploits.led_unauth_control",
    "led_unauth_control": "wamble.exploits.led_unauth_control",
    "notify": "wamble.exploits.notify_capture",
    "notify-capture": "wamble.exploits.notify_capture",
    "notify_capture": "wamble.exploits.notify_capture",
    "replay": "wamble.exploits.replay",
    "persistence": "wamble.exploits.persistence_test",
    "persistence-test": "wamble.exploits.persistence_test",
    "persistence_test": "wamble.exploits.persistence_test",
    "deface": "wamble.exploits.deface",
    "adv": "wamble.exploits.adv_harvest",
    "adv-harvest": "wamble.exploits.adv_harvest",
    "adv_harvest": "wamble.exploits.adv_harvest",
    "fuzz": "wamble.exploits.gatt_fuzz",
    "gatt-fuzz": "wamble.exploits.gatt_fuzz",
    "gatt_fuzz": "wamble.exploits.gatt_fuzz",
}


def _run(main_fn: Callable[[], Coroutine[Any, Any, None]], stopped: str = "Cancelled.") -> None:
    """Run an async ``main`` as a console entry point, exiting cleanly on Ctrl-C.

    *stopped* is the word shown on interrupt, matching the message each script
    prints when run directly (most say "Cancelled."; the live watcher says
    "Stopped.").
    """
    try:
        asyncio.run(main_fn())
    except KeyboardInterrupt:
        console.print(f"\n[yellow]{stopped}[/yellow]")


def scan() -> None:
    from wamble.scan import main

    _run(main)


def watch() -> None:
    from wamble.watch import main

    _run(main, "Stopped.")


def enum() -> None:
    from wamble.enum import main

    _run(main)


def gatt() -> None:
    from wamble.interactive import main

    _run(main)


def find() -> None:
    from wamble.find import main

    _run(main)


def battery() -> None:
    from wamble.battery import main

    _run(main)


def device_info() -> None:
    from wamble.device_info import main

    _run(main)


def mtu() -> None:
    from wamble.mtu import main

    _run(main)


def params() -> None:
    from wamble.params import main

    _run(main)


def ctf() -> None:
    from wamble.ctf import main

    _run(main)


def export() -> None:
    from wamble.export import main

    _run(main)


def bench() -> None:
    from wamble.bench import main

    _run(main)


def range_monitor() -> None:
    # Named range_monitor, not range, so it does not shadow the builtin in this
    # module. The command is still wamble-range (see pyproject [project.scripts]).
    from wamble.range import main

    _run(main, "Stopped.")


def pair() -> None:
    from wamble.pair import main

    _run(main)


def batch() -> None:
    from wamble.batch import main

    _run(main)


def profile() -> None:
    from wamble.profiles import main

    _run(main, "Stopped.")


def adv_log() -> None:
    from wamble.adv_log import main

    _run(main, "Stopped.")


def notify_log() -> None:
    from wamble.notify_log import main

    _run(main, "Stopped.")


def targets() -> None:
    # The target-profile manager is synchronous (it only reads and writes a JSON
    # file), so it is called directly rather than through the asyncio _run helper.
    from wamble.targets import main

    main()


def report() -> None:
    from wamble.report import main

    _run(main)


def analyze() -> None:
    from wamble.analyze import main

    _run(main)


def doctor() -> None:
    from wamble.doctor import main

    _run(main)


def tui() -> None:
    from wamble.tui import main

    main()


def _print_root_help() -> None:
    console.print(
        "WAMBLE: Windows And Mac BLE\n"
        "\n"
        "Usage:\n"
        "  wamble                  launch the menu TUI\n"
        "  wamble tui              launch the menu TUI\n"
        "  wamble doctor           preflight OS, libraries, adapter, and file paths\n"
        "  wamble report DEVICE    read-only combined assessment report\n"
        "  wamble analyze FILE     offline read-only analysis of logs and snapshots\n"
        "  wamble <tool> [args]    run a toolkit command (scan, enum, gatt, ...)\n"
        "  wamble exploit <name>   run an authorized exploit PoC (gates unchanged)\n"
        "\n"
        "Tools: scan, watch, enum, gatt, find, battery, device-info, mtu, params,\n"
        "       ctf, export, bench, range, pair, batch, profile, adv-log,\n"
        "       notify-log, targets, report, analyze\n"
        "Exploits: recon, posture, notify, adv, led, replay, persistence, deface, fuzz\n"
        "\n"
        "Each tool also remains available as wamble-<tool>. Pass --help after a\n"
        "tool or exploit name for that command's own options."
    )


def _dispatch_exploit(argv: list[str]) -> None:
    if not argv or argv[0] in {"-h", "--help"}:
        names = ", ".join(sorted({k for k in _EXPLOIT_MODULES if "-" not in k and "_" not in k}))
        console.print(f"Usage: wamble exploit <name> [args]\nNames: {names}")
        return
    name = argv[0]
    module_name = _EXPLOIT_MODULES.get(name)
    if module_name is None:
        console.print(f"[red]Unknown exploit {name!r}.[/red] Try: wamble exploit --help")
        sys.exit(2)
    import importlib

    module = importlib.import_module(module_name)
    sys.argv = [f"wamble-exploit-{name}", *argv[1:]]
    _run(module.main)


def main(argv: list[str] | None = None) -> None:
    """Root ``wamble`` console entry point."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"tui", "--tui"}:
        if args and args[0] in {"tui", "--tui"}:
            sys.argv = ["wamble-tui", *args[1:]]
        tui()
        return
    if args[0] in {"-h", "--help", "help"}:
        _print_root_help()
        return
    if args[0] in {"-V", "--version"}:
        from wamble import __version__

        print(__version__)
        return
    if args[0] == "doctor":
        sys.argv = ["wamble-doctor", *args[1:]]
        doctor()
        return
    if args[0] == "exploit":
        _dispatch_exploit(args[1:])
        return
    wrapper_name = _TOOL_ALIASES.get(args[0])
    if wrapper_name is None:
        console.print(f"[red]Unknown command {args[0]!r}.[/red] Try: wamble --help")
        sys.exit(2)
    sys.argv = [f"wamble-{args[0]}", *args[1:]]
    globals()[wrapper_name]()
