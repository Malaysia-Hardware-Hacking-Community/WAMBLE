"""Cross-platform rich TUI for WAMBLE: ``wamble`` / ``wamble tui``.

The menu launches the same tools as ``ble_tui.sh`` and ``ble_tui.ps1``: all
``wamble-*`` commands, the exploit submenu with authorization prompts, a
scan-cache device picker, and an ``--uncached`` toggle for Windows GATT cache
bypass. No Bluetooth protocol logic lives here.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from wamble import __version__
from wamble.common import (
    advertised_scan_name,
    capture_search_dirs,
    learned_identity,
    load_targets,
    preferred_scan_target,
)
from wamble.exploits.common import list_capture_files, resolve_capture

console = Console()

TOOLKIT_ITEMS = (
    ("Scan advertisements", "scan"),
    ("Watch advertisements live", "watch"),
    ("Log advertisements", "adv_log"),
    ("Enumerate GATT + reads", "enum"),
    ("Interactive GATT client", "gatt"),
    ("Batch GATT commands", "batch"),
    ("Find UUID", "find"),
    ("Battery level", "battery"),
    ("Device information", "device_info"),
    ("Read SIG profile", "profile"),
    ("ATT MTU", "mtu"),
    ("Connection params (--get)", "params"),
    ("Export GATT snapshot", "export"),
    ("Diff GATT snapshots", "export_diff"),
    ("Connection benchmark", "bench"),
    ("Signal / range monitor", "range"),
    ("Log notifications", "notify_log"),
    ("Pair / unpair", "pair"),
    ("Manage target aliases", "targets"),
    ("Assessment report", "report"),
    ("Analyze saved logs/snapshots", "analyze"),
    ("Doctor / preflight", "doctor"),
    ("Delete saved scans", "clear_scans"),
)

EXPLOIT_ITEMS = (
    ("Unauthenticated GATT harvest (read-only)", "recon", False),
    ("Security-posture assessment (read-only)", "posture", False),
    ("Notification capture (read-only)", "notify", False),
    ("Passive advertisement harvest", "adv", False),
    ("LED control PoC (gated)", "led", True),
    ("Capture-replay / forgery (gated)", "replay", True),
    ("Persistence across reboot (gated)", "persistence", True),
    ("Device-name deface (gated)", "deface", True),
    ("GATT write fuzzer (gated)", "fuzz", True),
)

_MODULE = {
    "scan": "wamble.scan",
    "watch": "wamble.watch",
    "adv_log": "wamble.adv_log",
    "enum": "wamble.enum",
    "gatt": "wamble.interactive",
    "batch": "wamble.batch",
    "find": "wamble.find",
    "battery": "wamble.battery",
    "device_info": "wamble.device_info",
    "profile": "wamble.profiles",
    "mtu": "wamble.mtu",
    "params": "wamble.params",
    "export": "wamble.export",
    "bench": "wamble.bench",
    "range": "wamble.range",
    "notify_log": "wamble.notify_log",
    "pair": "wamble.pair",
    "targets": "wamble.targets",
    "report": "wamble.report",
    "analyze": "wamble.analyze",
    "doctor": "wamble.doctor",
}

_EXPLOIT_MODULE = {
    "recon": "wamble.exploits.recon_dump",
    "posture": "wamble.exploits.posture_scan",
    "notify": "wamble.exploits.notify_capture",
    "adv": "wamble.exploits.adv_harvest",
    "led": "wamble.exploits.led_unauth_control",
    "replay": "wamble.exploits.replay",
    "persistence": "wamble.exploits.persistence_test",
    "deface": "wamble.exploits.deface",
    "fuzz": "wamble.exploits.gatt_fuzz",
}


def scans_dir() -> Path:
    path = Path.cwd() / "scans"
    path.mkdir(parents=True, exist_ok=True)
    return path


def latest_scan_file() -> Path | None:
    files = sorted(scans_dir().glob("scan-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def load_scan_records(path: Path | None = None) -> list[dict]:
    path = path or latest_scan_file()
    if path is None or not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return list(data.get("devices") or [])


def picker_rows(records: list[dict] | None = None) -> list[tuple[str, str, str]]:
    """Return ``(target, rssi, label)`` rows for the scan-cache picker."""
    records = load_scan_records() if records is None else records
    targets = load_targets()
    rows = []
    ordered = sorted(
        records,
        key=lambda d: d.get("rssi") if d.get("rssi") is not None else -999,
        reverse=True,
    )
    for record in ordered:
        address = str(record.get("address") or "").strip()
        if not address:
            continue
        advertised = advertised_scan_name(record)
        label = (
            advertised
            or learned_identity(address, advertised)
            or record.get("display")
            or "(unnamed)"
        )
        rssi = "—" if record.get("rssi") is None else str(record.get("rssi"))
        target = preferred_scan_target(record, records, targets)
        rows.append((target, rssi, str(label)))
    return rows


def connection_flags(uncached: bool) -> list[str]:
    return ["--uncached"] if uncached else []


def run_module(module: str, args: list[str]) -> int:
    cmd = [sys.executable, "-m", module, *args]
    console.print(f"[dim]$ {' '.join(cmd)}[/dim]")
    try:
        completed = subprocess.run(cmd, check=False)
    except KeyboardInterrupt:
        console.print("[yellow]Cancelled.[/yellow]")
        return 130
    console.print(f"[dim][exit {completed.returncode}][/dim]")
    Prompt.ask("Press Enter to return", default="")
    return completed.returncode


def ask(prompt: str, default: str = "") -> str:
    return Prompt.ask(prompt, default=default).strip()


def choose(title: str, items: list[str]) -> int:
    table = Table(title=title, header_style="bold cyan")
    table.add_column("#", justify="right", style="yellow")
    table.add_column("Action")
    for index, item in enumerate(items, start=1):
        table.add_row(str(index), item)
    console.print(table)
    raw = Prompt.ask("Select", default="q")
    if raw.casefold() in {"q", "b", ""}:
        return -1
    try:
        choice = int(raw)
    except ValueError:
        return -1
    if 1 <= choice <= len(items):
        return choice - 1
    return -1


def pick_device() -> str:
    records = load_scan_records()
    if not records:
        run_scan_cache()
        records = load_scan_records()
    while True:
        rows = picker_rows(records)
        labels = ["Rescan now"]
        labels.extend(f"{name}  {rssi} dBm  {target}" for target, rssi, name in rows)
        labels.append("Type a name/address manually")
        idx = choose("Target device — pick from last scan", labels)
        if idx < 0:
            return ""
        if idx == 0:
            run_scan_cache()
            records = load_scan_records()
            continue
        if idx == len(rows) + 1:
            return ask("Target device (name substring or address)")
        return rows[idx - 1][0]


def run_scan_cache(seconds: str = "8") -> None:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out = scans_dir() / f"scan-{stamp}.json"
    run_module("wamble.scan", ["-t", seconds, "--write-to", str(out)])


def require_auth(device: str) -> bool:
    return Confirm.ask(
        f"Authorized: do you own '{device}' / have permission?",
        default=False,
    )


class Session:
    def __init__(self, uncached: bool = False):
        self.uncached = uncached

    def flags(self) -> list[str]:
        return connection_flags(self.uncached)


def toolkit_action(session: Session, key: str) -> None:  # noqa: C901
    flags = session.flags()
    if key == "scan":
        seconds = ask("Scan seconds", "8")
        run_scan_cache(seconds or "8")
        return
    if key == "watch":
        timeout = ask("Timeout seconds (blank = until Ctrl-C)")
        args = ["--timeout", timeout] if timeout else []
        run_module("wamble.watch", args)
        return
    if key == "adv_log":
        out = ask("CSV output path (blank = stdout)")
        timeout = ask("Timeout seconds (blank = until Ctrl-C)")
        name = ask("Name substring filter (blank = all)")
        args: list[str] = []
        if out:
            args += ["-o", out]
        if timeout:
            args += ["--timeout", timeout]
        if name:
            args += ["-n", name]
        run_module("wamble.adv_log", args)
        return
    if key == "export_diff":
        old = ask("Old snapshot JSON")
        new = ask("New snapshot JSON")
        if old and new:
            run_module("wamble.export", ["--diff", old, new])
        return
    if key == "targets":
        targets_menu()
        return
    if key == "analyze":
        path = ask("Log or snapshot file to analyze")
        if not path:
            return
        out = ask("Markdown output path (blank = terminal summary)")
        args = [path]
        if out:
            args += ["-o", out]
        run_module("wamble.analyze", args)
        return
    if key == "doctor":
        run_module("wamble.doctor", [])
        return
    if key == "clear_scans":
        files = list(scans_dir().glob("scan-*.json"))
        if not files:
            console.print("[yellow]No saved scans.[/yellow]")
            return
        if Confirm.ask(f"Delete {len(files)} scan file(s)?", default=False):
            for path in files:
                path.unlink(missing_ok=True)
        return
    if key == "batch":
        device = pick_device()
        if not device:
            return
        script = ask("Command script path (or - for stdin)")
        if script:
            run_module("wamble.batch", [device, script, *flags])
        return
    if key == "find":
        device = pick_device()
        if not device:
            return
        uuid = ask("UUID substring")
        if uuid:
            run_module("wamble.find", [device, uuid, *flags])
        return
    if key == "profile":
        device = pick_device()
        if not device:
            return
        profile = ask("Profile heart-rate|thermometer|csc (blank = auto)")
        timeout = ask("Timeout seconds (blank = until Ctrl-C)")
        args = [device, *flags]
        if profile:
            args += ["-p", profile]
        if timeout:
            args += ["--timeout", timeout]
        run_module("wamble.profiles", args)
        return
    if key == "notify_log":
        device = pick_device()
        if not device:
            return
        out = ask("CSV output path (blank = stdout)")
        char = ask("Characteristic UUID/handle (blank = all notify/indicate)")
        timeout = ask("Timeout seconds (blank = until Ctrl-C)")
        args = [device, *flags]
        if out:
            args += ["-o", out]
        if char:
            args += ["-c", char]
        if timeout:
            args += ["--timeout", timeout]
        run_module("wamble.notify_log", args)
        return
    if key == "pair":
        device = pick_device()
        if not device:
            return
        char = ask("Encrypted char UUID to trigger/verify pairing (blank = none)")
        args = [device, *flags]
        if char:
            args += ["--char", char]
        run_module("wamble.pair", args)
        return
    if key == "export":
        device = pick_device()
        if not device:
            return
        out = ask("Output JSON path (blank = stdout)")
        args = [device, *flags]
        if out:
            args += ["-o", out]
        run_module("wamble.export", args)
        return
    if key == "range":
        device = pick_device()
        if not device:
            return
        timeout = ask("Timeout seconds (blank = until Ctrl-C)")
        args = [device]
        if timeout:
            args += ["--timeout", timeout]
        run_module("wamble.range", args)
        return
    if key == "params":
        device = pick_device()
        if device:
            run_module("wamble.params", [device, "--get", *flags])
        return
    if key == "enum":
        device = pick_device()
        if device:
            run_module("wamble.enum", [device, "--readable", *flags])
        return
    if key in _MODULE:
        device = pick_device()
        if device:
            run_module(_MODULE[key], [device, *flags])


def exploit_action(session: Session, key: str, gated: bool) -> None:
    device = pick_device()
    if not device:
        return
    if gated and not require_auth(device):
        console.print("[yellow]Not authorized — aborting.[/yellow]")
        return
    flags = session.flags()
    module = _EXPLOIT_MODULE[key]
    if key == "led":
        run_module(module, [device, "--authorized", "--demo", *flags])
        return
    if key == "replay":
        cap = ask("Capture file to replay")
        if cap:
            resolved = str(resolve_capture(cap))
            run_module(module, [device, "--authorized", "--from-capture", resolved, *flags])
        return
    if key == "deface":
        restore = Confirm.ask("Restore original name instead of defacing?", default=False)
        args = [device, "--authorized", *flags]
        if restore:
            args.append("--restore")
        run_module(module, args)
        return
    if key == "persistence":
        phase = ask("Phase arm|verify", "arm")
        if phase == "verify":
            run_module(module, ["verify", device, "--authorized", *flags])
            return
        value = ask("Value to persist, hex (known-valid!)")
        if value:
            run_module(module, ["arm", device, "--authorized", "--write", value, *flags])
        return
    if key == "fuzz":
        execute = Confirm.ask("Execute writes? (No = dry run)", default=False)
        args = [device]
        if execute:
            # --execute without --authorized is refused by gatt_fuzz itself;
            # the TUI already required authorization above.
            args += ["--authorized", "--execute"]
        run_module(module, [*args, *flags])
        return
    if key == "notify":
        seconds = ask("Capture seconds", "12")
        run_module(module, [device, "--duration", seconds or "12", *flags])
        return
    if key == "adv":
        seconds = ask("Listen seconds", "25")
        run_module(module, [device, "--timeout", seconds or "25"])
        return
    run_module(module, [device, *flags])


def targets_menu() -> None:
    while True:
        idx = choose(
            "Saved target aliases (wamble-targets)",
            [
                "List aliases",
                "Add / update alias",
                "Remove alias",
                "Show profiles file path",
            ],
        )
        if idx < 0:
            return
        if idx == 0:
            run_module("wamble.targets", ["list"])
        elif idx == 1:
            name = ask("Alias (without @)")
            ident = ask("Name substring or address")
            if name and ident:
                run_module("wamble.targets", ["add", name, ident])
        elif idx == 2:
            name = ask("Alias to remove")
            if name:
                run_module("wamble.targets", ["remove", name])
        elif idx == 3:
            run_module("wamble.targets", ["path"])


def view_captures() -> None:
    files = list_capture_files()
    if not files:
        dirs = ", ".join(str(p) for p in capture_search_dirs())
        console.print(f"[yellow]No captures yet in {dirs}.[/yellow]")
        Prompt.ask("Press Enter to return", default="")
        return
    labels = [path.name for path in files]
    idx = choose("Evidence captures", labels)
    if idx < 0:
        return
    console.print(files[idx].read_text(encoding="utf-8"))
    Prompt.ask("Press Enter to return", default="")


def toolkit_menu(session: Session) -> None:
    while True:
        labels = [f"{title} ({key})" for title, key in TOOLKIT_ITEMS]
        idx = choose("BLE Toolkit", labels)
        if idx < 0:
            return
        toolkit_action(session, TOOLKIT_ITEMS[idx][1])


def exploit_menu(session: Session) -> None:
    while True:
        labels = [title for title, _key, _gated in EXPLOIT_ITEMS]
        idx = choose("BLE-Exploits  ·  authorized / own-device only", labels)
        if idx < 0:
            return
        _title, key, gated = EXPLOIT_ITEMS[idx]
        exploit_action(session, key, gated)


def ctf_menu(session: Session) -> None:  # noqa: C901
    device = pick_device()
    if not device:
        return
    while True:
        idx = choose(
            f"BLE CTF client — target: {device}",
            [
                "Enumerate (handles)",
                "Score (read 0x002a)",
                "MTU check",
                "Read handle",
                "Write hex to handle",
                "Write string to handle",
                "Submit flag string (0x002c)",
                "Listen notify/indicate + trigger",
                "Read-loop",
            ],
        )
        if idx < 0:
            return
        base = ["-b", device, *session.flags()]
        if idx == 0:
            run_module("wamble.ctf", [*base, "enum"])
        elif idx == 1:
            run_module("wamble.ctf", [*base, "score"])
        elif idx == 2:
            run_module("wamble.ctf", [*base, "mtu"])
        elif idx == 3:
            handle = ask("Handle (e.g. 0x002e)")
            if handle:
                run_module("wamble.ctf", [*base, "read", "-a", handle])
        elif idx == 4:
            handle = ask("Handle")
            value = ask("Hex value (e.g. 41)")
            if handle and value:
                run_module("wamble.ctf", [*base, "write", "-a", handle, "-n", value])
        elif idx == 5:
            handle = ask("Handle")
            text = ask("String")
            if handle:
                run_module("wamble.ctf", [*base, "writestr", "-a", handle, "-s", text])
        elif idx == 6:
            text = ask("Flag string")
            if text:
                run_module("wamble.ctf", [*base, "submit", "-s", text])
        elif idx == 7:
            handle = ask("Handle")
            trigger = ask("Trigger hex (blank = none)")
            if handle:
                args = [*base, "listen", "-a", handle]
                if trigger:
                    args += ["-n", trigger]
                run_module("wamble.ctf", args)
        elif idx == 8:
            handle = ask("Handle", "0x003e")
            count = ask("Count", "1001")
            run_module("wamble.ctf", [*base, "readloop", "-a", handle, "-c", count])


def main() -> None:
    parser = argparse.ArgumentParser(description="WAMBLE menu TUI")
    parser.add_argument(
        "--uncached",
        action="store_true",
        help="Pass --uncached to connecting tools (Windows GATT cache bypass)",
    )
    args = parser.parse_args()
    session = Session(uncached=args.uncached)
    console.print(Panel(f"[bold]WAMBLE[/bold] v{__version__}  Windows And Mac BLE", expand=False))
    if sys.platform == "win32":
        session.uncached = Confirm.ask(
            "Bypass Windows GATT cache (--uncached) for this session?",
            default=args.uncached,
        )
    while True:
        idx = choose(
            "Main menu",
            [
                "BLE Toolkit — scan, enumerate, read/write",
                "BLE-Exploits — authorized vulnerability PoCs",
                "BLE CTF client — gatttool-style handle I/O",
                "View captures — JSON evidence",
                "Quit",
            ],
        )
        if idx in {-1, 4}:
            return
        if idx == 0:
            toolkit_menu(session)
        elif idx == 1:
            exploit_menu(session)
        elif idx == 2:
            ctf_menu(session)
        elif idx == 3:
            view_captures()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/yellow]")
