"""Preflight checks for a WAMBLE install: ``wamble doctor``.

Reports the OS, Python and library versions, how this platform names BLE
addresses, a short adapter scan, Bluetooth-unavailable hints, and the per-user
files WAMBLE reads and writes. The scan is skipped with ``--no-scan``.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import platform
import sys
from typing import Any

from wamble import __version__
from wamble.common import (
    bluetooth_unavailable_hint,
    captures_path,
    console,
    identities_path,
    is_bluetooth_unavailable,
    scan_address_kind,
    targets_path,
)


def _pkg_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "not installed"


def collect_static() -> dict[str, Any]:
    """Return the hardware-free doctor fields."""
    return {
        "wamble": __version__,
        "os": platform.platform(),
        "system": sys.platform,
        "python": sys.version.split()[0],
        "bleak": _pkg_version("bleak"),
        "rich": _pkg_version("rich"),
        "address_kind": scan_address_kind(),
        "targets": str(targets_path()),
        "identities": str(identities_path()),
        "captures": str(captures_path()),
        "bluetooth_hint": bluetooth_unavailable_hint(),
    }


async def probe_adapter(timeout: float = 3.0) -> dict[str, Any]:
    """Run a short BLE scan and report adapter health plus devices seen."""
    from bleak import BleakScanner

    seen: set[str] = set()

    def _count(device, _adv) -> None:
        address = str(getattr(device, "address", "") or "")
        if address:
            seen.add(address)

    try:
        scanner = BleakScanner(detection_callback=_count)
        async with scanner:
            await asyncio.sleep(timeout)
    except Exception as exc:
        if is_bluetooth_unavailable(exc):
            return {
                "ok": False,
                "error": str(exc) or type(exc).__name__,
                "hint": bluetooth_unavailable_hint(),
                "devices": 0,
            }
        return {
            "ok": False,
            "error": str(exc) or type(exc).__name__,
            "hint": bluetooth_unavailable_hint(),
            "devices": 0,
        }
    return {"ok": True, "error": "", "hint": "", "devices": len(seen)}


def render(report: dict[str, Any]) -> None:
    """Print a doctor report as plain labelled lines."""
    console.print(f"[bold]WAMBLE doctor[/bold]  v{report['wamble']}")
    console.print(f"  OS:            {report['os']} ({report['system']})")
    console.print(f"  Python:        {report['python']}")
    console.print(f"  bleak:         {report['bleak']}")
    console.print(f"  rich:          {report['rich']}")
    console.print(f"  Address kind:  {report['address_kind']}")
    console.print(f"  Targets file:  {report['targets']}")
    console.print(f"  Identities:    {report['identities']}")
    console.print(f"  Captures dir:  {report['captures']}")
    adapter = report.get("adapter")
    if adapter is None:
        console.print("  Adapter scan:  skipped")
        return
    if adapter["ok"]:
        console.print(f"  Adapter scan:  ok ({adapter['devices']} device(s) seen)")
        return
    console.print(f"  [red]Adapter scan:  failed ({adapter['error']})[/red]")
    console.print(f"  [yellow]{adapter['hint']}[/yellow]")


async def run_doctor(*, scan: bool = True, timeout: float = 3.0) -> dict[str, Any]:
    """Collect and print the doctor report. Returns the structured result."""
    report = collect_static()
    if scan:
        report["adapter"] = await probe_adapter(timeout)
    else:
        report["adapter"] = None
    render(report)
    return report


async def main() -> None:
    parser = argparse.ArgumentParser(description="Check this WAMBLE install and BLE adapter.")
    parser.add_argument(
        "--no-scan",
        action="store_true",
        help="Skip the short adapter scan (hardware-free preflight)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="Seconds to scan when probing the adapter (default: 3)",
    )
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    report = await run_doctor(scan=not args.no_scan, timeout=args.timeout)
    adapter = report.get("adapter")
    if adapter is not None and not adapter.get("ok"):
        sys.exit(1)


def main_sync() -> None:
    asyncio.run(main())
