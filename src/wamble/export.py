"""Export a device's GATT tree to JSON, and diff two exports.

`wamble-export "Device"` connects, walks every service, characteristic and
descriptor, and writes a structured JSON snapshot (to a file with `-o`, or to
stdout). `wamble-export --diff old.json new.json` compares two snapshots offline
and reports what a firmware update (or a different unit) changed: services and
characteristics added or removed, descriptors added or removed, characteristic
properties that changed, and characteristic/descriptor values when both
snapshots recorded them.

`--format whad` emits WHAD's profile JSON so a snapshot can be opened with
WHAD tools. `--show FILE` renders either a WAMBLE or a WHAD profile offline.
`--convert FILE --format wamble|whad` rewrites a saved profile between the two
schemas without connecting.

The snapshot is deliberately stable and sorted so two exports of the same device
diff cleanly.

macOS handle caveat: CoreBluetooth does not expose real ATT handles, so bleak
synthesizes them. Declaration/value handles in a WHAD export are therefore
best-effort on macOS; prefer UUIDs when comparing across platforms.

Raw advertisement caveat: bleak on macOS and Windows does not hand WAMBLE the
raw ADV_IND / SCAN_RSP bytes WHAD captures from HCI, so WHAD ``devinfo``
``adv_data`` and ``scan_rsp`` are empty strings unless a future backend can
supply them.

Address-type caveat: Windows and Linux typically report a public MAC
(``addr_type`` 0). macOS CoreBluetooth hands out a per-host UUID rather than a
BLE address, so ``addr_type`` is left unset (``null``) unless the snapshot
already recorded a value. Hard-coding random (1) would be inaccurate.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from typing import Any

from bleak import BleakClient, normalize_uuid_str
from rich.console import Console

from wamble.common import (
    add_connection_args,
    connect,
    connection_kwargs,
    fmt_bytes,
    short_uuid,
    uuid_name,
)
from wamble.gatt import is_descriptor, read_target

console = Console()

#: GATT characteristic property bits (Bluetooth Core Spec, Vol 3, Part G).
_PROPERTY_BITS = {
    "broadcast": 0x01,
    "read": 0x02,
    "write-without-response": 0x04,
    "write": 0x08,
    "notify": 0x10,
    "indicate": 0x20,
    "authenticated-signed-writes": 0x40,
    "extended-properties": 0x80,
}

_PRIMARY_SERVICE = "2800"
_CHAR_DECL = "2803"


def canonical_uuid(uuid: Any) -> str:
    """Return a lowercase 128-bit UUID, expanding 16/32-bit SIG forms."""
    text = str(uuid or "").strip()
    if not text:
        return ""
    try:
        return normalize_uuid_str(text)
    except (AttributeError, TypeError, ValueError):
        return text.casefold()


def properties_bitmask(props: Any) -> int:
    """Encode a bleak property list as the WHAD/SIG integer bitmask."""
    mask = 0
    for prop in props or []:
        mask |= _PROPERTY_BITS.get(str(prop), 0)
    return mask


def _hex_uuid(uuid: Any) -> str:
    """WHAD-style UUID: uppercase 16-bit when possible, else the full string."""
    short = short_uuid(uuid)
    if len(short) == 4:
        return short.upper()
    return str(uuid)


def _descriptor_entry(desc: Any, value: bytes | None = None) -> dict:
    entry = {
        "uuid": str(desc.uuid),
        "short": short_uuid(desc.uuid),
        "name": uuid_name(desc.uuid),
        "handle": desc.handle,
    }
    if value is not None:
        entry["value_hex"] = bytes(value).hex()
    return entry


def _characteristic_entry(char: Any, value: bytes | None = None, descriptors=None) -> dict:
    entry = {
        "uuid": str(char.uuid),
        "short": short_uuid(char.uuid),
        "name": uuid_name(char.uuid),
        "handle": char.handle,
        "properties": sorted(char.properties),
        "descriptors": descriptors
        if descriptors is not None
        else sorted(
            (_descriptor_entry(d) for d in char.descriptors),
            key=lambda d: d["uuid"],
        ),
    }
    if value is not None:
        entry["value_hex"] = bytes(value).hex()
    return entry


def _service_entry(svc: Any, characteristics=None) -> dict:
    return {
        "uuid": str(svc.uuid),
        "short": short_uuid(svc.uuid),
        "name": uuid_name(svc.uuid),
        "handle": getattr(svc, "handle", None),
        "characteristics": characteristics
        if characteristics is not None
        else sorted(
            (_characteristic_entry(c) for c in svc.characteristics),
            key=lambda c: c["uuid"],
        ),
    }


def build_tree(client: BleakClient) -> dict:
    """Build the JSON-ready GATT snapshot for a connected *client*."""
    services = sorted(
        (_service_entry(s) for s in client.services),
        key=lambda s: s["uuid"],
    )
    return {
        "format": "wamble",
        "device": {"name": client.name, "address": str(client.address)},
        "exported_at": datetime.now(UTC).isoformat(),
        "services": services,
    }


async def _read_if_possible(client, target) -> bytes | None:
    """Read a readable characteristic or a descriptor; None on refusal/skip."""
    if not is_descriptor(target) and "read" not in getattr(target, "properties", []):
        return None
    try:
        return bytes(await read_target(client, target))
    except Exception:
        return None


async def build_tree_with_values(client: BleakClient) -> dict:
    """Like :func:`build_tree`, but reads every readable attribute."""
    services = []
    for svc in client.services:
        chars = []
        for char in svc.characteristics:
            value = await _read_if_possible(client, char)
            descriptors = []
            for desc in char.descriptors:
                dval = await _read_if_possible(client, desc)
                descriptors.append(_descriptor_entry(desc, dval))
            descriptors.sort(key=lambda d: d["uuid"])
            chars.append(_characteristic_entry(char, value, descriptors))
        chars.sort(key=lambda c: c["uuid"])
        services.append(_service_entry(svc, chars))
    services.sort(key=lambda s: s["uuid"])
    return {
        "format": "wamble",
        "device": {"name": client.name, "address": str(client.address)},
        "exported_at": datetime.now(UTC).isoformat(),
        "services": services,
    }


def _char_handles(char: dict) -> tuple[int, int]:
    """Return (declaration handle, value handle) for a WAMBLE characteristic."""
    handle = int(char.get("handle") or 0)
    if sys.platform == "darwin":
        # CoreBluetooth/bleak: synthesized handle is the declaration handle.
        return handle, handle + 1 if handle else 0
    declaration = handle - 1 if handle else 0
    return declaration, handle


def wamble_to_whad(tree: dict) -> dict:
    """Convert a WAMBLE snapshot into WHAD profile JSON."""
    services_out = []
    services = list(tree.get("services") or [])
    # Preserve discovery order by handle when handles exist.
    services.sort(
        key=lambda s: (s.get("handle") is None, s.get("handle") or 0, s.get("uuid") or "")
    )
    for index, svc in enumerate(services):
        start = int(svc.get("handle") or 0)
        chars_out = []
        max_handle = start
        for char in svc.get("characteristics") or []:
            decl, value_handle = _char_handles(char)
            max_handle = max(max_handle, decl, value_handle)
            descriptors = []
            for desc in char.get("descriptors") or []:
                dhandle = int(desc.get("handle") or 0)
                max_handle = max(max_handle, dhandle)
                descriptors.append(
                    {
                        "handle": dhandle,
                        "uuid": _hex_uuid(desc.get("uuid")),
                        "value": desc.get("value_hex") or "",
                    }
                )
            chars_out.append(
                {
                    "handle": decl,
                    "uuid": _CHAR_DECL,
                    "properties": properties_bitmask(char.get("properties") or []),
                    "security": 0,
                    "value": {
                        "handle": value_handle,
                        "uuid": _hex_uuid(char.get("uuid")),
                        "data": char.get("value_hex") or "",
                    },
                    "descriptors": descriptors,
                }
            )
        next_start = None
        if index + 1 < len(services):
            next_start = services[index + 1].get("handle")
        end = int(next_start) - 1 if next_start else max(max_handle, start)
        services_out.append(
            {
                "uuid": _hex_uuid(svc.get("uuid")),
                "type_uuid": _PRIMARY_SERVICE,
                "start_handle": start,
                "end_handle": end,
                "characteristics": chars_out,
            }
        )
    device = tree.get("device") or {}
    address = str(device.get("address") or "")
    if "addr_type" in device:
        addr_type = device.get("addr_type")
    elif sys.platform == "darwin":
        # CoreBluetooth UUID, not a public/random BLE address.
        addr_type = None
    else:
        addr_type = 0
    return {
        "services": services_out,
        "devinfo": {
            "bd_addr": address,
            "addr_type": addr_type,
            "adv_data": "",
            "scan_rsp": "",
        },
    }


def detect_profile_format(tree: dict) -> str:
    """Return ``whad`` or ``wamble`` for a loaded profile object."""
    if tree.get("format") == "wamble":
        return "wamble"
    if "devinfo" in tree:
        return "whad"
    services = tree.get("services") or []
    if services and "type_uuid" in services[0] and "start_handle" in services[0]:
        return "whad"
    return "wamble"


def whad_to_wamble(tree: dict) -> dict:
    """Convert a WHAD profile into the WAMBLE snapshot shape for --show/--diff."""
    services = []
    for svc in tree.get("services") or []:
        chars = []
        for char in svc.get("characteristics") or []:
            value = char.get("value") or {}
            props_mask = int(char.get("properties") or 0)
            props = [name for name, bit in _PROPERTY_BITS.items() if props_mask & bit]
            descriptors = [
                {
                    "uuid": canonical_uuid(desc.get("uuid")),
                    "short": short_uuid(desc.get("uuid") or ""),
                    "name": uuid_name(desc.get("uuid") or ""),
                    "handle": desc.get("handle"),
                    "value_hex": desc.get("value") or "",
                }
                for desc in char.get("descriptors") or []
            ]
            char_uuid = canonical_uuid(value.get("uuid") or char.get("uuid"))
            chars.append(
                {
                    "uuid": char_uuid,
                    "short": short_uuid(char_uuid),
                    "name": uuid_name(char_uuid),
                    "handle": value.get("handle") or char.get("handle"),
                    "properties": sorted(props),
                    "value_hex": value.get("data") or "",
                    "descriptors": descriptors,
                }
            )
        svc_uuid = canonical_uuid(svc.get("uuid"))
        services.append(
            {
                "uuid": svc_uuid,
                "short": short_uuid(svc_uuid),
                "name": uuid_name(svc_uuid),
                "handle": svc.get("start_handle"),
                "characteristics": chars,
            }
        )
    dev = tree.get("devinfo") or {}
    device = {"name": "", "address": dev.get("bd_addr") or ""}
    if "addr_type" in dev:
        device["addr_type"] = dev.get("addr_type")
    return {
        "format": "wamble",
        "device": device,
        "services": services,
    }


def _canonicalize_wamble_tree(tree: dict) -> dict:
    """Copy a WAMBLE tree with every UUID expanded to canonical 128-bit form."""
    services = []
    for svc in tree.get("services") or []:
        chars = []
        for char in svc.get("characteristics") or []:
            descriptors = []
            for desc in char.get("descriptors") or []:
                desc_uuid = canonical_uuid(desc.get("uuid"))
                descriptors.append({**desc, "uuid": desc_uuid, "short": short_uuid(desc_uuid)})
            char_uuid = canonical_uuid(char.get("uuid"))
            chars.append(
                {
                    **char,
                    "uuid": char_uuid,
                    "short": short_uuid(char_uuid),
                    "descriptors": descriptors,
                }
            )
        svc_uuid = canonical_uuid(svc.get("uuid"))
        services.append(
            {**svc, "uuid": svc_uuid, "short": short_uuid(svc_uuid), "characteristics": chars}
        )
    return {**tree, "format": tree.get("format") or "wamble", "services": services}


def normalize_tree(tree: dict) -> dict:
    """Return a WAMBLE-shaped tree regardless of the on-disk format."""
    if detect_profile_format(tree) == "whad":
        return whad_to_wamble(tree)
    return _canonicalize_wamble_tree(tree)


def dump_tree(tree: dict) -> str:
    return json.dumps(tree, indent=2)


def _occurrence_key(base: tuple, seen: dict[tuple, int]) -> tuple:
    """Disambiguate repeated UUIDs by occurrence index.

    Handles are not part of the key: WHAD conversion rewrites ATT handles
    (especially on macOS, where CoreBluetooth synthesizes them), and a
    WAMBLE-vs-WHAD diff of the same snapshot must still match.
    """
    occ = seen.get(base, 0)
    seen[base] = occ + 1
    return (*base, occ)


def _char_map(tree: dict) -> dict[tuple, dict]:
    """Map (service uuid, characteristic uuid, occurrence) -> entry."""
    out: dict[tuple, dict] = {}
    seen: dict[tuple, int] = {}
    for svc in tree.get("services", []):
        svc_uuid = canonical_uuid(svc.get("uuid"))
        for char in svc.get("characteristics", []):
            base = (svc_uuid, canonical_uuid(char.get("uuid")))
            out[_occurrence_key(base, seen)] = char
    return out


def _descriptor_map(tree: dict) -> dict[tuple, dict]:
    out: dict[tuple, dict] = {}
    seen: dict[tuple, int] = {}
    char_seen: dict[tuple, int] = {}
    for svc in tree.get("services", []):
        svc_uuid = canonical_uuid(svc.get("uuid"))
        for char in svc.get("characteristics", []):
            char_uuid = canonical_uuid(char.get("uuid"))
            char_base = (svc_uuid, char_uuid)
            char_occ = char_seen.get(char_base, 0)
            char_seen[char_base] = char_occ + 1
            for desc in char.get("descriptors", []):
                base = (svc_uuid, char_uuid, canonical_uuid(desc.get("uuid")), char_occ)
                out[_occurrence_key(base, seen)] = desc
    return out


def _sort_key(value):
    """Sort diff keys even when a handle is missing (``None`` vs ``int``)."""
    if isinstance(value, tuple):
        return tuple(_sort_key(part) for part in value)
    if value is None:
        return (0, "")
    if isinstance(value, int):
        return (1, value)
    return (2, str(value))


def _sorted_diff_keys(keys) -> list:
    return sorted(keys, key=_sort_key)


def diff_trees(old: dict, new: dict) -> dict:
    """Compare two GATT snapshots and return a structured diff.

    The result lists services and characteristics added or removed, descriptors
    added or removed, characteristics whose property set changed, and value
    changes when both snapshots recorded a value.
    """
    old, new = normalize_tree(old), normalize_tree(new)
    old_svcs = {canonical_uuid(s["uuid"]) for s in old.get("services", [])}
    new_svcs = {canonical_uuid(s["uuid"]) for s in new.get("services", [])}
    old_chars, new_chars = _char_map(old), _char_map(new)
    old_descs, new_descs = _descriptor_map(old), _descriptor_map(new)

    properties_changed = []
    values_changed = []
    for key in old_chars.keys() & new_chars.keys():
        before = sorted(old_chars[key].get("properties") or [])
        after = sorted(new_chars[key].get("properties") or [])
        if before != after:
            properties_changed.append(
                {
                    "service": key[0],
                    "characteristic": key[1],
                    "handle": key[2] if len(key) > 2 else None,
                    "from": before,
                    "to": after,
                }
            )
        old_val = old_chars[key].get("value_hex")
        new_val = new_chars[key].get("value_hex")
        if old_val is not None and new_val is not None and old_val != new_val:
            values_changed.append(
                {
                    "service": key[0],
                    "characteristic": key[1],
                    "handle": key[2] if len(key) > 2 else None,
                    "from": old_val,
                    "to": new_val,
                }
            )

    descriptor_values_changed = []
    for key in old_descs.keys() & new_descs.keys():
        old_val = old_descs[key].get("value_hex")
        new_val = new_descs[key].get("value_hex")
        if old_val is not None and new_val is not None and old_val != new_val:
            descriptor_values_changed.append(
                {
                    "service": key[0],
                    "characteristic": key[1],
                    "descriptor": key[2],
                    "from": old_val,
                    "to": new_val,
                }
            )

    return {
        "services_added": _sorted_diff_keys(new_svcs - old_svcs),
        "services_removed": _sorted_diff_keys(old_svcs - new_svcs),
        "characteristics_added": _sorted_diff_keys(new_chars.keys() - old_chars.keys()),
        "characteristics_removed": _sorted_diff_keys(old_chars.keys() - new_chars.keys()),
        "descriptors_added": _sorted_diff_keys(set(new_descs) - set(old_descs)),
        "descriptors_removed": _sorted_diff_keys(set(old_descs) - set(new_descs)),
        "properties_changed": properties_changed,
        "values_changed": values_changed,
        "descriptor_values_changed": descriptor_values_changed,
    }


def diff_is_empty(diff: dict) -> bool:
    """True when the two snapshots are equivalent."""
    return not any(diff.values())


def render_diff(diff: dict) -> None:
    """Print a structured diff as readable lines."""
    if diff_is_empty(diff):
        console.print("[green]No differences: the two snapshots match.[/green]")
        return

    for uuid in diff["services_added"]:
        console.print(f"[green]+ service[/green] {short_uuid(uuid)}")
    for uuid in diff["services_removed"]:
        console.print(f"[red]- service[/red] {short_uuid(uuid)}")
    for item in diff["characteristics_added"]:
        svc, char = item[0], item[1]
        console.print(f"[green]+ char[/green] {short_uuid(char)} (service {short_uuid(svc)})")
    for item in diff["characteristics_removed"]:
        svc, char = item[0], item[1]
        console.print(f"[red]- char[/red] {short_uuid(char)} (service {short_uuid(svc)})")
    for item in diff["descriptors_added"]:
        char, desc = item[1], item[2]
        console.print(f"[green]+ descr[/green] {short_uuid(desc)} (char {short_uuid(char)})")
    for item in diff["descriptors_removed"]:
        char, desc = item[1], item[2]
        console.print(f"[red]- descr[/red] {short_uuid(desc)} (char {short_uuid(char)})")
    for change in diff["properties_changed"]:
        before = ",".join(change["from"]) or "(none)"
        after = ",".join(change["to"]) or "(none)"
        console.print(
            f"[yellow]~ char[/yellow] {short_uuid(change['characteristic'])} "
            f"properties: {before} -> {after}"
        )
    for change in diff.get("values_changed", []):
        console.print(
            f"[yellow]~ value[/yellow] {short_uuid(change['characteristic'])} "
            f"{change['from'] or '(empty)'} -> {change['to'] or '(empty)'}"
        )
    for change in diff.get("descriptor_values_changed", []):
        console.print(
            f"[yellow]~ descr value[/yellow] {short_uuid(change['descriptor'])} "
            f"{change['from'] or '(empty)'} -> {change['to'] or '(empty)'}"
        )


def render_profile(tree: dict) -> None:
    """Print a WAMBLE or WHAD profile as a readable GATT listing."""
    kind = detect_profile_format(tree)
    normalized = normalize_tree(tree)
    device = normalized.get("device") or {}
    console.print(
        f"[bold]{kind.upper()} profile[/bold] "
        f"{device.get('name') or ''} {device.get('address') or ''}".rstrip()
    )
    if kind == "whad":
        console.print(
            "[dim]WHAD profile. On macOS, ATT handles are synthesized by "
            "CoreBluetooth; raw adv_data/scan_rsp are empty when the OS did not "
            "supply them.[/dim]"
        )
    for svc in normalized.get("services") or []:
        console.print(
            f"[cyan]Service[/cyan] {short_uuid(svc.get('uuid'))} "
            f"{svc.get('name') or uuid_name(svc.get('uuid') or '', '')} "
            f"handle={svc.get('handle')}"
        )
        for char in svc.get("characteristics") or []:
            props = ",".join(char.get("properties") or [])
            value = char.get("value_hex")
            extra = f" value={value}" if value else ""
            console.print(
                f"  [magenta]Char[/magenta] {short_uuid(char.get('uuid'))} "
                f"handle={char.get('handle')} [{props}]{extra}"
            )
            if value:
                try:
                    console.print(f"    {fmt_bytes(bytes.fromhex(value))}")
                except ValueError:
                    pass
            for desc in char.get("descriptors") or []:
                dval = desc.get("value_hex")
                d_extra = f" value={dval}" if dval else ""
                console.print(
                    f"    [dim]Desc[/dim] {short_uuid(desc.get('uuid'))} "
                    f"handle={desc.get('handle')}{d_extra}"
                )


def load_tree(path: str) -> dict:
    """Load a snapshot JSON file."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def run_diff(old_path: str, new_path: str) -> None:
    """Load two snapshots and print their diff."""
    old, new = load_tree(old_path), load_tree(new_path)
    console.print(f"[dim]diff {old_path} -> {new_path}[/dim]")
    render_diff(diff_trees(old, new))


def run_show(path: str) -> None:
    """Render a saved WAMBLE or WHAD profile without connecting."""
    render_profile(load_tree(path))


def convert_tree(tree: dict, fmt: str) -> dict:
    """Convert a loaded profile to ``wamble`` or ``whad``."""
    if fmt == "whad":
        if detect_profile_format(tree) == "whad":
            return tree
        return wamble_to_whad(normalize_tree(tree))
    return normalize_tree(tree)


def run_convert(path: str, fmt: str, output: str | None) -> None:
    """Rewrite a saved profile as WAMBLE or WHAD JSON without connecting."""
    converted = convert_tree(load_tree(path), fmt)
    text = dump_tree(converted)
    if output:
        with open(output, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
        console.print(f"[green]Converted profile written to {output}[/green]")
    else:
        print(text)


async def run_export(args: argparse.Namespace) -> None:
    """Connect, build the snapshot, and write it to a file or stdout."""
    client = await connect(
        args.device,
        args.scan_timeout,
        args.connect_timeout,
        **connection_kwargs(args),
    )
    if client is None:
        return
    try:
        tree = await build_tree_with_values(client) if args.with_values else build_tree(client)
        if args.format == "whad":
            tree = wamble_to_whad(tree)
    finally:
        if client.is_connected:
            await client.disconnect()
            console.print("[dim]Disconnected.[/dim]")

    text = dump_tree(tree)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        console.print(f"[green]GATT snapshot written to {args.output}[/green]")
    else:
        print(text)


async def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Export a device's GATT tree to JSON, show a saved profile, "
            "diff two exports, or convert between WAMBLE and WHAD JSON."
        )
    )
    parser.add_argument(
        "device", nargs="?", help="Device address or name (omit with --diff/--show/--convert)"
    )
    parser.add_argument("-o", "--output", help="Write the snapshot to this file (default: stdout)")
    parser.add_argument(
        "--diff",
        nargs=2,
        metavar=("OLD", "NEW"),
        help="Compare two snapshot files and print the differences (no device needed)",
    )
    parser.add_argument(
        "--show",
        metavar="FILE",
        help="Render a saved WAMBLE or WHAD profile JSON (no device needed)",
    )
    parser.add_argument(
        "--convert",
        metavar="FILE",
        help="Convert a saved profile between WAMBLE and WHAD JSON (no device needed)",
    )
    parser.add_argument(
        "--with-values",
        action="store_true",
        help="Read readable characteristics and descriptors into the snapshot",
    )
    parser.add_argument(
        "--format",
        choices=("wamble", "whad"),
        default="wamble",
        help="Snapshot schema: WAMBLE (default) or WHAD profile JSON",
    )
    add_connection_args(parser)
    args = parser.parse_args()

    if args.diff:
        run_diff(args.diff[0], args.diff[1])
        return
    if args.show:
        run_show(args.show)
        return
    if args.convert:
        run_convert(args.convert, args.format, args.output)
        return
    if not args.device:
        parser.error("a device is required unless --diff, --show, or --convert is given")
    await run_export(args)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/yellow]")
