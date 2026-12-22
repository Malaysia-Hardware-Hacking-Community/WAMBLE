import argparse
import asyncio
import json
import sys

from rich.console import Console

from wamble.common import (
    GATTTableBuilder,
    add_connection_args,
    connect,
    connection_kwargs,
    decode_bytes,
    describe_gatt_error,
    fmt_bytes,
    format_properties,
    is_gatt_refusal,
    remember_identity,
    short_uuid,
    show_value,
    uuid_name,
)
from wamble.device_info import read_identity

console = Console()
err = Console(stderr=True)


#: Well-known SIG UUIDs highlighted by --ctf-mode and useful in ordinary enum.
INTERESTING_UUIDS = {
    "180a": "Device Information Service",
    "2a00": "Device Name",
    "2a01": "Appearance",
    "2a05": "Service String",
    "2a07": "Precision Pointer",
    "2a37": "Heart Rate Measurement",
    "2a38": "Body Sensor Location",
    "2a85": "Alert Notification Control Point",
    "2a86": "Alert Notification Status",
    "2a87": "Group Notification Configuration",
    "2a88": "Direct Find",
    "2a89": "Find Me Target",
    "2a8a": "Find Me Target",
}

#: Backward-compatible alias for the previous CTF-oriented name.
CTF_INTERESTING_UUIDS = INTERESTING_UUIDS


def _cacheable_advertised_name(name: str | None, address: str) -> str:
    """Return a stable advertised name, or ``""`` when *name* is only the address.

    bleak falls back to the device address (or a macOS CoreBluetooth UUID) when
    the peripheral advertised no name. Persisting ``name:<addr-or-uuid>`` would
    pollute the identity cache, so those fallbacks are dropped.
    """
    text = (name or "").strip()
    if not text or text == "(unnamed)":
        return ""
    addr = str(address or "").strip()
    if text.casefold() == addr.casefold():
        return ""
    compact = text.replace(":", "").replace("-", "")
    addr_compact = addr.replace(":", "").replace("-", "")
    if compact and compact.casefold() == addr_compact.casefold():
        return ""
    if len(text) == 36 and text.count("-") == 4:
        return ""
    return text


def _status(args) -> Console:
    return err if getattr(args, "json", False) else console


async def main():  # noqa: C901
    parser = argparse.ArgumentParser(
        description="Connect and enumerate GATT services, characteristics and descriptors."
    )
    parser.add_argument("device", help="Device identifier from a scan (address or name)")
    add_connection_args(parser)
    parser.add_argument(
        "--readable",
        action="store_true",
        help="Attempt reads on characteristics reporting the read property.",
    )
    parser.add_argument(
        "--writable",
        action="store_true",
        help="List characteristics reporting a write property (does not write).",
    )
    parser.add_argument(
        "--notify",
        action="store_true",
        help="Subscribe to notifications on characteristics.",
    )
    parser.add_argument(
        "--indicate",
        action="store_true",
        help="Subscribe to indications on characteristics.",
    )
    parser.add_argument(
        "--ctf-mode",
        action="store_true",
        help="Highlight well-known UUIDs and attempt common reads (optional CTF workflow).",
    )
    parser.add_argument(
        "--filter-uuid",
        help="Only enumerate characteristics matching this UUID substring (case-insensitive).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Write a JSON enumeration to stdout (status stays on stderr).",
    )
    args = parser.parse_args()
    out = _status(args)
    report: dict = {
        "device": args.device,
        "identity": "",
        "characteristics": [],
        "reads": [],
        "writable": [],
    }

    if args.scan_timeout <= 0:
        parser.error("--scan-timeout must be positive")
    if args.connect_timeout <= 0:
        parser.error("--connect-timeout must be positive")

    client = None

    try:
        client = await connect(
            args.device,
            args.scan_timeout,
            args.connect_timeout,
            **connection_kwargs(args),
        )
        if client is None:
            out.print("[red]Failed to connect.[/red]")
            sys.exit(1)

        identity = await read_identity(client)
        if identity:
            report["identity"] = identity
            if not args.json:
                console.print(f"[bold]Device:[/bold] {identity}")
            remember_identity(
                client.address,
                identity,
                advertised_name=_cacheable_advertised_name(client.name, client.address),
            )

        count = 0
        builder = GATTTableBuilder(title="GATT Attributes", header_style="bold cyan")
        builder.add_services(client)
        filter_uuid = args.filter_uuid.lower() if args.filter_uuid else None

        all_chars: list = []
        for _svc, chars in builder.services:
            for ch in chars.values():
                if filter_uuid and filter_uuid not in str(ch.uuid).lower():
                    continue
                all_chars.append(ch)

        if args.readable or args.ctf_mode:
            for _svc, chars in builder.services:
                for ch in chars.values():
                    if filter_uuid and filter_uuid not in str(ch.uuid).lower():
                        continue
                    if "read" not in ch.properties:
                        continue
                    interesting = short_uuid(ch.uuid) in INTERESTING_UUIDS
                    mark = " [bold magenta]<-- interesting[/bold magenta]" if interesting else ""
                    try:
                        value = await client.read_gatt_char(ch)
                    except Exception as exc:
                        reason = describe_gatt_error(exc)
                        style = "dim" if is_gatt_refusal(exc) else "yellow"
                        report["reads"].append(
                            {
                                "uuid": str(ch.uuid),
                                "handle": ch.handle,
                                "error": reason,
                            }
                        )
                        if not args.json:
                            console.print(
                                f"[{style}]Read {ch.uuid} (handle {ch.handle}){mark}: "
                                f"{reason}[/{style}]"
                            )
                        continue
                    raw = bytes(value)
                    report["reads"].append(
                        {
                            "uuid": str(ch.uuid),
                            "handle": ch.handle,
                            "hex": raw.hex(),
                            "text": decode_bytes(raw),
                        }
                    )
                    if not args.json:
                        console.print(f"\n[cyan]Read {ch.uuid} (handle {ch.handle}){mark}[/cyan]")
                        show_value(value, label="  ")

        if args.writable:
            if not args.json:
                console.print("\n[cyan]Writable characteristics:[/cyan]")
            for _svc, chars in builder.services:
                for ch in chars.values():
                    if "write" in ch.properties or "write-without-response" in ch.properties:
                        report["writable"].append({"uuid": str(ch.uuid), "handle": ch.handle})
                        if not args.json:
                            console.print(f"  [green]{ch.uuid}[/green] (handle {ch.handle})")

        if args.notify or args.indicate:
            if not args.json:
                console.print("\n[cyan]Subscribe notifications/indications:[/cyan]")

            def _notification_handler(sender, data):
                text = decode_bytes(data)
                if args.ctf_mode and text:
                    target = err if args.json else console
                    target.print(f"[green]{short_uuid(sender.uuid)}: {text}[/green]")
                else:
                    target = err if args.json else console
                    target.print(
                        f"[green]{short_uuid(sender.uuid)} notified ({len(data)} bytes)[/green]"
                    )

            for _svc, chars in builder.services:
                for ch in chars.values():
                    if filter_uuid and filter_uuid not in str(ch.uuid).lower():
                        continue
                    if not ({"notify", "indicate"} & set(ch.properties)):
                        continue
                    kind = "notify" if "notify" in ch.properties else "indicate"
                    try:
                        await client.start_notify(ch, _notification_handler)
                        count += 1
                        if not args.json:
                            console.print(
                                f"  [green]subscribed[/green] {ch.uuid} (handle {ch.handle}, {kind})"
                            )
                    except Exception as exc:
                        reason = describe_gatt_error(exc)
                        style = "dim" if is_gatt_refusal(exc) else "yellow"
                        if not args.json:
                            console.print(f"  [{style}]cannot {kind} {ch.uuid}: {reason}[/{style}]")

            if not args.json:
                console.print(f"\n[dim]{count} subscription(s) active.[/dim]")

        if args.ctf_mode:
            if not args.json:
                console.print("\n[bold]=== CTF MODE: attempting reads on common UUIDs ===[/bold]")
            found_flags = []

            for _svc, chars in builder.services:
                for ch in chars.values():
                    if filter_uuid and filter_uuid not in str(ch.uuid).lower():
                        continue
                    uuid_16 = short_uuid(ch.uuid)
                    label = INTERESTING_UUIDS.get(uuid_16)
                    if label is None or "read" not in ch.properties:
                        continue
                    try:
                        value = await client.read_gatt_char(ch)
                    except Exception as exc:
                        reason = describe_gatt_error(exc)
                        style = "dim" if is_gatt_refusal(exc) else "yellow"
                        if not args.json:
                            console.print(
                                f"  [{style}]Read {ch.uuid} ({label}): {reason}[/{style}]"
                            )
                        continue
                    text = decode_bytes(value)
                    if not args.json:
                        console.print(
                            f"  [magenta]Read {ch.uuid} ({label}):[/magenta] {fmt_bytes(value)}"
                        )
                    if text and not text.startswith("("):
                        found_flags.append((ch.uuid, text))

            if not args.json:
                if found_flags:
                    console.print(
                        f"\n[bold green]Readable text values: {len(found_flags)}[/bold green]"
                    )
                    for uuid, text in found_flags[:10]:
                        console.print(f"  - {uuid}: {text}")
                else:
                    console.print(
                        "[dim]No well-known standard UUIDs with the read property found.[/dim]"
                    )

        if not args.json:
            console.print("\n[bold]All characteristics:[/bold]")
        for _svc, chars in builder.services:
            for ch in chars.values():
                if filter_uuid and filter_uuid not in str(ch.uuid).lower():
                    continue

                props_str = format_properties(ch.properties)
                name = uuid_name(ch.uuid)
                name_label = f" ({name})" if name else ""
                entry = {
                    "uuid": str(ch.uuid),
                    "name": name,
                    "handle": ch.handle,
                    "properties": list(ch.properties),
                    "descriptors": [
                        {"uuid": str(d.uuid), "handle": d.handle} for d in ch.descriptors
                    ],
                }
                report["characteristics"].append(entry)
                if args.json:
                    continue
                console.print(
                    f"  [cyan]UUID {ch.uuid}[/cyan]{name_label} "
                    f"handle={ch.handle} props={props_str}"
                )

                descrs = ch.descriptors
                if descrs:
                    console.print(f"    [dim]Descriptors ({len(descrs)}):[/dim]")
                    for d in descrs[:5]:
                        d_name = uuid_name(d.uuid)
                        d_label = f" ({d_name})" if d_name else ""
                        console.print(
                            f"      [dim]  {short_uuid(d.uuid)}{d_label} (handle {d.handle})[/dim]"
                        )
                    if len(descrs) > 5:
                        console.print(f"      [dim]... and {len(descrs) - 5} more[/dim]")

        if not args.json:
            console.print(f"\n[dim]Total characteristics enumerated: {len(all_chars)}[/dim]")
        else:
            print(json.dumps(report, indent=2))

        if (args.notify or args.indicate) and count:
            if not args.json:
                console.print("\n[dim]Streaming updates. Press Ctrl-C to disconnect.[/dim]")
            await asyncio.Event().wait()

    except Exception as exc:
        out.print(f"[red]Enumeration failed: {exc or type(exc).__name__}[/red]")
        sys.exit(1)

    finally:
        if client is not None and client.is_connected:
            await client.disconnect()
            if not args.json:
                console.print("[dim]Disconnected.[/dim]")
            else:
                err.print("[dim]Disconnected.[/dim]")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/yellow]")
