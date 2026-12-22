"""Offline, read-only analysis of WAMBLE logs and GATT snapshots.

``wamble analyze FILE`` auto-detects advertisement CSVs, notification CSVs,
scan JSON / NDJSON, and WAMBLE or WHAD GATT profiles. It never opens a
Bluetooth connection and never writes to a device.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from wamble.common import decode_bytes, short_uuid
from wamble.company_ids import COMPANY_IDS
from wamble.exploits.common import looks_sensitive
from wamble.export import detect_profile_format, normalize_tree

console = Console()
err = Console(stderr=True)

ADV_LOG_FIELDS = ("timestamp", "address", "name", "rssi", "service_uuids", "manufacturer")
NOTIFY_LOG_FIELDS = (
    "timestamp",
    "elapsed",
    "characteristic",
    "handle",
    "length",
    "value_hex",
    "text",
)


def shannon_entropy(payloads: list[bytes]) -> float:
    """Shannon entropy in bits per byte across concatenated *payloads*."""
    blob = b"".join(payloads)
    if not blob:
        return 0.0
    counts = Counter(blob)
    length = len(blob)
    return -sum((n / length) * math.log2(n / length) for n in counts.values())


def _parse_timestamp(value: str) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _rssi_stats(values: list[int]) -> dict[str, float | int | None]:
    if not values:
        return {"min": None, "mean": None, "max": None}
    return {"min": min(values), "mean": sum(values) / len(values), "max": max(values)}


def _company_id_from_manufacturer(text: str) -> int | None:
    raw = (text or "").strip()
    if not raw:
        return None
    token = raw.split(":", 1)[0].strip()
    token = token.split()[-1] if token else ""
    token = token.lower().removeprefix("0x")
    try:
        return int(token, 16)
    except ValueError:
        return None


def detect_format(path: Path) -> str:
    """Return the detected input kind for *path*."""
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if not stripped:
        raise ValueError(f"{path} is empty")
    if stripped[0] in "{[":
        return _detect_json_format(stripped)
    header = stripped.splitlines()[0]
    columns = [c.strip() for c in next(csv.reader([header]))]
    lowered = [c.casefold() for c in columns]
    if all(field in lowered for field in ADV_LOG_FIELDS):
        return "adv-log"
    if all(field in lowered for field in NOTIFY_LOG_FIELDS):
        return "notify-log"
    raise ValueError(f"Unrecognised file format: {path}")


def _looks_like_wamble_export(data: dict) -> bool:
    """True when *data* is a WAMBLE GATT snapshot rather than an arbitrary dict."""
    if data.get("format") == "wamble":
        return True
    services = data.get("services")
    if not isinstance(services, list):
        return False
    if not services:
        return "device" in data
    first = services[0]
    return isinstance(first, dict) and "characteristics" in first


def _detect_json_format(stripped: str) -> str:
    if stripped[0] == "[":
        return "scan-json"
    first_line = stripped.splitlines()[0]
    try:
        first = json.loads(first_line)
    except ValueError:
        first = None
    if isinstance(first, dict) and "address" in first and "devices" not in first:
        return "scan-ndjson"
    data = json.loads(stripped)
    if isinstance(data, list):
        return "scan-json"
    if not isinstance(data, dict):
        raise ValueError("JSON input must be an object or array")
    if "devices" in data:
        return "scan-json"
    kind = detect_profile_format(data)
    if kind == "whad":
        return "whad-profile"
    if _looks_like_wamble_export(data):
        return "wamble-export"
    raise ValueError("JSON object is not a scan, WAMBLE export, or WHAD profile")


def _read_csv(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _scan_records_from_json(path: Path, kind: str) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    if kind == "scan-ndjson":
        records = []
        for line in text.splitlines():
            line = line.strip()
            if line:
                records.append(json.loads(line))
        return records
    data = json.loads(text)
    if isinstance(data, list):
        return data
    return list(data.get("devices") or [])


def _adv_rows_from_scan(records: list[dict]) -> list[dict[str, str]]:
    rows = []
    for record in records:
        uuids = record.get("service_uuids") or []
        uuid_text = ";".join(str(u) for u in uuids) if isinstance(uuids, list) else str(uuids)
        manufacturer = record.get("manufacturer") or record.get("manufacturer_data") or ""
        rows.append(
            {
                "timestamp": str(record.get("timestamp") or ""),
                "address": str(record.get("address") or ""),
                "name": str(record.get("name") or record.get("local_name") or ""),
                "rssi": "" if record.get("rssi") is None else str(record.get("rssi")),
                "service_uuids": uuid_text,
                "manufacturer": str(manufacturer),
            }
        )
    return rows


def _ingest_adv_row(
    row: dict[str, str],
    by_device: dict[str, dict[str, Any]],
    uuid_counts: Counter[str],
    vendor_counts: Counter[str],
    name_addrs: dict[str, set[str]],
    mfr_addrs: dict[str, set[str]],
) -> None:
    address = row.get("address") or ""
    name = row.get("name") or ""
    manufacturer = row.get("manufacturer") or ""
    entry = by_device.setdefault(address, {"name": name, "rssi": [], "sightings": 0})
    entry["sightings"] += 1
    if name and not entry["name"]:
        entry["name"] = name
    rssi_text = (row.get("rssi") or "").strip()
    if rssi_text:
        try:
            entry["rssi"].append(int(float(rssi_text)))
        except ValueError:
            pass
    for uuid in (row.get("service_uuids") or "").split(";"):
        uuid = uuid.strip()
        if uuid:
            uuid_counts[short_uuid(uuid)] += 1
    company_id = _company_id_from_manufacturer(manufacturer)
    if company_id is not None:
        vendor_counts[COMPANY_IDS.get(company_id, f"0x{company_id:04X}")] += 1
    if name and name != "(unnamed)" and address:
        name_addrs[name].add(address)
    if manufacturer and address:
        mfr_addrs[manufacturer].add(address)


def _rotation_hints(
    name_addrs: dict[str, set[str]], mfr_addrs: dict[str, set[str]]
) -> list[dict[str, Any]]:
    rotation = []
    for name, addrs in sorted(name_addrs.items()):
        if len(addrs) > 1:
            rotation.append({"kind": "name", "value": name, "addresses": sorted(addrs)})
    for payload, addrs in sorted(mfr_addrs.items()):
        if len(addrs) > 1:
            rotation.append({"kind": "manufacturer", "value": payload, "addresses": sorted(addrs)})
    return rotation


def analyze_advertisements(rows: list[dict[str, str]], *, address_kind: str = "") -> dict:
    """Summarise advertisement sightings."""
    timestamps = [ts for ts in (_parse_timestamp(r.get("timestamp", "")) for r in rows) if ts]
    addresses = {r.get("address") or "" for r in rows if r.get("address")}
    names = {r.get("name") or "" for r in rows if r.get("name") and r.get("name") != "(unnamed)"}
    by_device: dict[str, dict[str, Any]] = {}
    uuid_counts: Counter[str] = Counter()
    vendor_counts: Counter[str] = Counter()
    name_addrs: dict[str, set[str]] = defaultdict(set)
    mfr_addrs: dict[str, set[str]] = defaultdict(set)

    for row in rows:
        _ingest_adv_row(row, by_device, uuid_counts, vendor_counts, name_addrs, mfr_addrs)

    rotation = _rotation_hints(name_addrs, mfr_addrs)
    devices = [
        {
            "address": address,
            "name": entry["name"],
            "sightings": entry["sightings"],
            "rssi": _rssi_stats(entry["rssi"]),
        }
        for address, entry in sorted(by_device.items())
    ]
    span = None
    if timestamps:
        span = {
            "start": min(timestamps).isoformat(),
            "end": max(timestamps).isoformat(),
            "seconds": (max(timestamps) - min(timestamps)).total_seconds(),
        }
    notes = []
    if rotation:
        notes.append("The same name or manufacturer payload appeared under multiple addresses.")
        if address_kind == "corebluetooth-uuid":
            notes.append(
                "On macOS, CoreBluetooth UUIDs are ephemeral and rotate across "
                "reboots; that is expected and is not a Bluetooth MAC change."
            )
    return {
        "kind": "advertisements",
        "sightings": len(rows),
        "time_span": span,
        "unique_addresses": len(addresses),
        "unique_names": len(names),
        "rotation_hints": rotation,
        "vendors": dict(vendor_counts.most_common()),
        "service_uuids": dict(uuid_counts.most_common()),
        "devices": devices,
        "notes": notes,
    }


def _payload_bytes(row: dict[str, str]) -> bytes:
    hex_text = (row.get("value_hex") or "").replace(" ", "")
    if not hex_text:
        return b""
    try:
        return bytes.fromhex(hex_text)
    except ValueError:
        return b""


def analyze_notifications(rows: list[dict[str, str]]) -> dict:
    """Summarise notification CSV rows per characteristic."""
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        key = row.get("characteristic") or row.get("handle") or "(unknown)"
        grouped[str(key)].append(row)

    characteristics = []
    for key, items in sorted(grouped.items()):
        payloads = [_payload_bytes(item) for item in items]
        lengths = [len(p) for p in payloads]
        elapsed = []
        for item in items:
            try:
                elapsed.append(float(item.get("elapsed") or 0))
            except ValueError:
                continue
        duration = (max(elapsed) - min(elapsed)) if len(elapsed) >= 2 else 0.0
        distinct = {p.hex() for p in payloads}
        changes = sum(1 for a, b in itertools.pairwise(payloads) if a != b)
        runs = 1 if payloads else 0
        longest_run = 1 if payloads else 0
        current = 1
        for prev, cur in itertools.pairwise(payloads):
            if cur == prev:
                current += 1
                longest_run = max(longest_run, current)
            else:
                runs += 1
                current = 1
        characteristics.append(
            {
                "characteristic": key,
                "count": len(items),
                "rate_hz": (len(items) / duration) if duration > 0 else None,
                "length_min": min(lengths) if lengths else 0,
                "length_max": max(lengths) if lengths else 0,
                "entropy_bits": shannon_entropy(payloads),
                "distinct_payloads": len(distinct),
                "change_rate": (changes / (len(payloads) - 1)) if len(payloads) > 1 else 0.0,
                "repeated_runs": runs,
                "longest_repeated_run": longest_run,
            }
        )
    return {
        "kind": "notifications",
        "count": len(rows),
        "characteristics": characteristics,
    }


def analyze_gatt(tree: dict) -> dict:
    """Summarise a normalised WAMBLE GATT snapshot."""
    normalized = normalize_tree(tree)
    counts = {
        "read": 0,
        "write": 0,
        "write_without_response": 0,
        "notify": 0,
        "indicate": 0,
    }
    writable_no_rsp = []
    sensitive = []
    unauth_reads = []
    for svc in normalized.get("services") or []:
        for char in svc.get("characteristics") or []:
            props = set(char.get("properties") or [])
            for name, key in (
                ("read", "read"),
                ("write", "write"),
                ("write-without-response", "write_without_response"),
                ("notify", "notify"),
                ("indicate", "indicate"),
            ):
                if name in props:
                    counts[key] += 1
            uuid = str(char.get("uuid") or "")
            handle = char.get("handle")
            if "write-without-response" in props:
                writable_no_rsp.append({"uuid": uuid, "handle": handle})
            value_hex = char.get("value_hex")
            if value_hex:
                try:
                    raw = bytes.fromhex(str(value_hex).replace(" ", ""))
                except ValueError:
                    raw = b""
                text = decode_bytes(raw)
                if looks_sensitive(uuid, text):
                    sensitive.append({"uuid": uuid, "handle": handle, "value_hex": value_hex})
                if "read" in props:
                    unauth_reads.append({"uuid": uuid, "handle": handle, "value_hex": value_hex})
    return {
        "kind": "gatt",
        "format": detect_profile_format(tree),
        "device": normalized.get("device") or {},
        "services": len(normalized.get("services") or []),
        "characteristic_counts": counts,
        "writable_without_response": writable_no_rsp,
        "sensitive_reads": sensitive,
        "unauthenticated_reads": unauth_reads,
    }


def analyze_file(path: str | Path) -> dict:
    """Detect *path*'s format and return a structured analysis."""
    file_path = Path(path)
    kind = detect_format(file_path)
    if kind == "adv-log":
        result = analyze_advertisements(_read_csv(file_path))
    elif kind == "notify-log":
        result = analyze_notifications(_read_csv(file_path))
    elif kind in {"scan-json", "scan-ndjson"}:
        records = _scan_records_from_json(file_path, kind)
        address_kind = ""
        if records:
            address_kind = str(records[0].get("address_kind") or "")
        result = analyze_advertisements(_adv_rows_from_scan(records), address_kind=address_kind)
    else:
        tree = json.loads(file_path.read_text(encoding="utf-8"))
        result = analyze_gatt(tree)
    result["source"] = str(file_path)
    result["detected_format"] = kind
    return result


def render_markdown(report: dict) -> str:
    """Render an analysis report as Markdown."""
    lines = [
        f"# WAMBLE analysis: {report.get('source') or 'input'}",
        "",
        f"- Detected format: `{report.get('detected_format')}`",
        f"- Kind: `{report.get('kind')}`",
        "",
        "This analysis is offline and read-only.",
        "",
    ]
    kind = report.get("kind")
    if kind == "advertisements":
        lines += _markdown_advertisements(report)
    elif kind == "notifications":
        lines += _markdown_notifications(report)
    else:
        lines += _markdown_gatt(report)
    lines.append("")
    return "\n".join(lines)


def _markdown_advertisements(report: dict) -> list[str]:
    span = report.get("time_span") or {}
    lines = [
        "## Advertisements",
        "",
        f"- Sightings: {report.get('sightings', 0)}",
        f"- Unique addresses: {report.get('unique_addresses', 0)}",
        f"- Unique names: {report.get('unique_names', 0)}",
    ]
    if span:
        lines.append(f"- Time span: {span.get('start')} → {span.get('end')}")
    lines += ["", "### Devices", ""]
    for device in report.get("devices") or []:
        rssi = device.get("rssi") or {}
        lines.append(
            f"- `{device.get('address')}` {device.get('name') or ''} "
            f"sightings={device.get('sightings')} "
            f"RSSI {rssi.get('min')}/{rssi.get('mean')}/{rssi.get('max')}"
        )
    if report.get("rotation_hints"):
        lines += ["", "### Possible address rotation", ""]
        for hint in report["rotation_hints"]:
            addrs = ", ".join(f"`{a}`" for a in hint.get("addresses") or [])
            lines.append(f"- {hint.get('kind')} `{hint.get('value')}` → {addrs}")
    for note in report.get("notes") or []:
        lines.append(f"- {note}")
    if report.get("vendors"):
        lines += ["", "### Vendors", ""]
        for vendor, count in (report.get("vendors") or {}).items():
            lines.append(f"- {vendor}: {count}")
    return lines


def _markdown_notifications(report: dict) -> list[str]:
    lines = ["## Notifications", "", f"- Count: {report.get('count', 0)}", ""]
    lines.extend(
        (
            f"- `{char.get('characteristic')}` n={char.get('count')} "
            f"len {char.get('length_min')}-{char.get('length_max')} "
            f"entropy={char.get('entropy_bits'):.3f} "
            f"distinct={char.get('distinct_payloads')} "
            f"longest_run={char.get('longest_repeated_run')}"
        )
        for char in report.get("characteristics") or []
    )
    return lines


def _markdown_gatt(report: dict) -> list[str]:
    counts = report.get("characteristic_counts") or {}
    return [
        "## GATT snapshot",
        "",
        f"- Services: {report.get('services', 0)}",
        f"- Read: {counts.get('read', 0)}",
        f"- Write: {counts.get('write', 0)}",
        f"- Write without response: {counts.get('write_without_response', 0)}",
        f"- Notify: {counts.get('notify', 0)}",
        f"- Indicate: {counts.get('indicate', 0)}",
        f"- Sensitive reads: {len(report.get('sensitive_reads') or [])}",
        f"- Unauthenticated reads with values: {len(report.get('unauthenticated_reads') or [])}",
    ]


def render_terminal(report: dict) -> None:
    """Print a Rich summary of *report*."""
    console.print(
        f"[bold]WAMBLE analyze[/bold] {report.get('source')} "
        f"[dim]({report.get('detected_format')})[/dim]"
    )
    kind = report.get("kind")
    if kind == "advertisements":
        _render_adv(report)
    elif kind == "notifications":
        _render_notify(report)
    else:
        _render_gatt(report)


def _render_adv(report: dict) -> None:
    span = report.get("time_span") or {}
    console.print(
        f"Sightings {report.get('sightings')} · "
        f"addresses {report.get('unique_addresses')} · "
        f"names {report.get('unique_names')}"
    )
    if span:
        console.print(f"Time span: {span.get('start')} → {span.get('end')}")
    table = Table(title="Devices", header_style="bold cyan")
    table.add_column("Address")
    table.add_column("Name")
    table.add_column("Sightings", justify="right")
    table.add_column("RSSI min/mean/max")
    for device in report.get("devices") or []:
        rssi = device.get("rssi") or {}
        mean = rssi.get("mean")
        mean_text = f"{mean:.1f}" if isinstance(mean, float) else "—"
        table.add_row(
            str(device.get("address") or ""),
            str(device.get("name") or ""),
            str(device.get("sightings") or 0),
            f"{rssi.get('min')}/{mean_text}/{rssi.get('max')}",
        )
    console.print(table)
    for hint in report.get("rotation_hints") or []:
        console.print(
            f"[yellow]Possible rotation[/yellow] {hint.get('kind')} "
            f"{hint.get('value')}: {', '.join(hint.get('addresses') or [])}"
        )
    for note in report.get("notes") or []:
        console.print(f"[dim]{note}[/dim]")
    if report.get("vendors"):
        console.print("Vendors: " + ", ".join(f"{k} ({v})" for k, v in report["vendors"].items()))
    if report.get("service_uuids"):
        top = list(report["service_uuids"].items())[:8]
        console.print("Service UUIDs: " + ", ".join(f"{k} ({v})" for k, v in top))


def _render_notify(report: dict) -> None:
    table = Table(title="Notifications", header_style="bold cyan")
    table.add_column("Characteristic")
    table.add_column("Count", justify="right")
    table.add_column("Len")
    table.add_column("Entropy", justify="right")
    table.add_column("Distinct", justify="right")
    table.add_column("Longest run", justify="right")
    for char in report.get("characteristics") or []:
        table.add_row(
            str(char.get("characteristic")),
            str(char.get("count")),
            f"{char.get('length_min')}-{char.get('length_max')}",
            f"{char.get('entropy_bits'):.3f}",
            str(char.get("distinct_payloads")),
            str(char.get("longest_repeated_run")),
        )
    console.print(table)


def _render_gatt(report: dict) -> None:
    counts = report.get("characteristic_counts") or {}
    console.print(
        f"Services {report.get('services')} · "
        f"read {counts.get('read')} · write {counts.get('write')} · "
        f"write-cmd {counts.get('write_without_response')} · "
        f"notify {counts.get('notify')} · indicate {counts.get('indicate')}"
    )
    console.print(
        f"Writable without response: {len(report.get('writable_without_response') or [])}; "
        f"sensitive reads: {len(report.get('sensitive_reads') or [])}; "
        f"unauthenticated reads with values: {len(report.get('unauthenticated_reads') or [])}"
    )
    for item in report.get("sensitive_reads") or []:
        console.print(f"  [yellow]sensitive[/yellow] {short_uuid(item.get('uuid'))}")


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Offline read-only analysis of WAMBLE logs and GATT snapshots."
    )
    parser.add_argument("file", help="adv-log CSV, notify-log CSV, scan JSON, or GATT profile")
    parser.add_argument("-o", "--output", help="Write a Markdown report to this file")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Write machine-readable JSON to stdout (status goes to stderr)",
    )
    args = parser.parse_args()
    path = Path(args.file)
    if not path.is_file():
        err.print(f"[red]File not found: {path}[/red]")
        sys.exit(1)
    try:
        report = analyze_file(path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        err.print(f"[red]Could not analyse {path}: {exc}[/red]")
        sys.exit(1)
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        render_terminal(report)
    if args.output:
        out_path = Path(args.output)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(render_markdown(report), encoding="utf-8")
        except OSError as exc:
            err.print(f"[red]Could not write {out_path}: {exc}[/red]")
            sys.exit(1)
        status = err if args.json else console
        status.print(f"[green]Wrote {out_path}[/green]")


if __name__ == "__main__":
    import asyncio

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/yellow]")
