"""Read-only combined assessment report: ``wamble report`` / ``wamble-report``.

Connects once, then merges advertisement identity, a GATT export with values,
an unauthenticated read harvest, and a posture assessment into one JSON file
and one Markdown file. Nothing is written to the device.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from wamble.common import (
    add_connection_args,
    connect,
    connection_kwargs,
    console,
    scan_address_kind,
)
from wamble.device_info import read_identity
from wamble.exploits.posture_scan import assess
from wamble.exploits.recon_dump import harvest
from wamble.export import build_tree_with_values, wamble_to_whad
from wamble.identify import identify


def render_markdown(report: dict) -> str:
    """Render a combined assessment as GitHub-flavoured Markdown."""
    device = report.get("device") or {}
    lines = [
        f"# WAMBLE assessment: {device.get('name') or device.get('address') or 'device'}",
        "",
        f"- Address: `{device.get('address') or ''}`",
        f"- Address kind: `{report.get('address_kind') or ''}`",
        f"- Identity: {report.get('identity') or '(none)'}",
        f"- Generated: {report.get('generated_at') or ''}",
        "",
        "This report is read-only: it connects, reads, and classifies. It never writes.",
        "",
        "## Posture",
        "",
    ]
    posture = report.get("posture") or {}
    counts = posture.get("counts") or {}
    if counts:
        lines.append(
            f"Readable {counts.get('read_ok', 0)}/{counts.get('readable', 0)}, "
            f"writable {counts.get('writable', 0)}, "
            f"notify/indicate {counts.get('notifiable', 0)}."
        )
        lines.append("")
    for finding in posture.get("findings") or []:
        lines.append(f"- **{finding.get('severity')}**: {finding.get('title')}")
        lines.append(f"  - {finding.get('detail')}")
    harvest = report.get("harvest") or {}
    lines += [
        "",
        "## Unauthenticated reads",
        "",
        f"Read {harvest.get('read_ok', 0)}/{harvest.get('readable', 0)} readable "
        f"characteristics ({harvest.get('sensitive', 0)} flagged sensitive).",
        "",
        "## GATT services",
        "",
    ]
    for svc in (report.get("export") or {}).get("services") or []:
        lines.append(f"- `{svc.get('short') or svc.get('uuid')}` {svc.get('name') or ''}".rstrip())
        for char in svc.get("characteristics") or []:
            value = char.get("value_hex") or ""
            extra = f" = `{value}`" if value else ""
            lines.append(
                f"  - `{char.get('short') or char.get('uuid')}` handle {char.get('handle')}{extra}"
            )
    lines.append("")
    return "\n".join(lines)


def identity_from_scan_record(target: str, address: str, scans_dir: Path | None = None) -> str:
    """Best identity string from the newest matching saved scan record, or ``""``."""
    directory = scans_dir if scans_dir is not None else Path.cwd() / "scans"
    if not directory.is_dir():
        return ""
    files = sorted(directory.glob("scan-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    needles = {str(target or "").casefold(), str(address or "").casefold()}
    needles.discard("")
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for record in data.get("devices") or []:
            addr = str(record.get("address") or "")
            name = str(record.get("name") or "")
            display = str(record.get("display") or "").strip()
            if addr.casefold() not in needles and name.casefold() not in needles:
                continue
            if display and display not in {"(unnamed)", name}:
                return display.lstrip("· ").strip()
            manufacturer = str(record.get("manufacturer_data") or "").strip()
            if manufacturer:
                return manufacturer
            if name and name != "(unnamed)":
                return name
    return ""


async def build_report(client, target: str, adv=None) -> dict:
    """Build the combined read-only report for an already-connected *client*."""
    export = await build_tree_with_values(client)
    harvested = await harvest(client)
    posture = await assess(client, target)
    identity = ""
    if adv is not None:
        identity = identify(adv)
    if not identity:
        try:
            identity = await read_identity(client)
        except Exception:
            identity = ""
    if not identity:
        identity = identity_from_scan_record(target, str(getattr(client, "address", "") or ""))
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "device": {
            "name": client.name,
            "address": str(client.address),
            "target": target,
        },
        "address_kind": scan_address_kind(),
        "identity": identity,
        "export": export,
        "whad": wamble_to_whad(export),
        "harvest": harvested,
        "posture": posture,
    }


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Read-only combined BLE assessment report (scan identity, GATT, harvest, posture)."
    )
    parser.add_argument("device", help="Device address or name")
    parser.add_argument(
        "-o",
        "--output",
        default="wamble-report",
        help="Output basename for .json and .md (default: wamble-report)",
    )
    add_connection_args(parser)
    args = parser.parse_args()

    client = await connect(
        args.device,
        args.scan_timeout,
        args.connect_timeout,
        **connection_kwargs(args),
    )
    if client is None:
        return
    try:
        report = await build_report(client, args.device)
    finally:
        if client.is_connected:
            await client.disconnect()
            console.print("[dim]Disconnected.[/dim]")

    base = Path(args.output)
    json_path = base.with_suffix(".json") if base.suffix.lower() != ".json" else base
    md_path = json_path.with_suffix(".md")
    json_path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    console.print(f"[green]Wrote {json_path} and {md_path}[/green]")
    console.print(render_markdown(report))


if __name__ == "__main__":
    import asyncio

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/yellow]")
