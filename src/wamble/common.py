import asyncio
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bleak import BleakClient, BleakScanner, normalize_uuid_str
from bleak.backends.device import BLEDevice
from bleak.uuids import uuidstr_to_str
from rich.console import Console
from rich.table import Table

#: Everything after the first dash of a Bluetooth SIG base UUID, i.e. the tail
#: of ``0000xxxx-0000-1000-8000-00805f9b34fb``.
BASE_UUID_SUFFIX = "0000-1000-8000-00805f9b34fb"

console = Console()


def fmt_bytes(data: Any) -> str:
    """Format bytes as hex string with spacing. Returns '(empty)' for empty/None."""
    if data is None:
        return "(empty)"
    try:
        b = bytes(data)
    except Exception:
        return "(invalid)"
    if len(b) == 0:
        return "(empty)"
    return b.hex(" ")


def decode_bytes(data: Any) -> str:
    """Decode bytes to a printable UTF-8 string, or '' when the value is binary.

    A value only counts as text when it decodes as UTF-8 *and* every character
    left after trailing NULs are stripped is printable (ordinary whitespace
    aside). This deliberately rejects values that merely contain a stray
    printable byte, such as ``00 64 00`` which would otherwise decode to an
    invisible-NUL ``"d"`` and masquerade as the letter d rather than the binary
    value it is. Returns '' for empty input, a decode failure, or binary data.
    """
    if data is None:
        return ""
    try:
        b = bytes(data)
    except Exception:
        return ""
    try:
        text = b.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    text = text.rstrip("\x00")
    if not text:
        return ""
    if all(ch.isprintable() or ch in "\t\n\r" for ch in text):
        return text
    return ""


def describe_value(data: Any) -> str | None:
    """A short, honest interpretation of a non-text characteristic value.

    Used for the second line under a hex dump when :func:`decode_bytes` found no
    text, so a binary value is explained rather than silently left bare (which
    reads like a bug next to a value that did decode). Small fixed-width values
    are shown as their little-endian unsigned integer, the convention for BLE
    scalar fields; anything else is reported as a byte count. Returns ``None``
    for empty input, where the hex line already says ``(empty)``.
    """
    if data is None:
        return None
    try:
        b = bytes(data)
    except Exception:
        return None
    if not b:
        return None
    if len(b) in (1, 2, 4, 8):
        value = int.from_bytes(b, "little")
        return f"{value} (uint{len(b) * 8}, little-endian)"
    return f"binary data, {len(b)} byte{'s' if len(b) != 1 else ''}"


def ascii_gutter(data: Any) -> str | None:
    """Render *data* as a hexdump-style ASCII column, or ``None`` if it has none.

    Each byte in the printable ASCII range (``0x20``-``0x7E``) is shown as its
    character and every other byte as ``.``, so readable text embedded in an
    otherwise binary value stays visible. For example a firmware field returning
    ``00 00 41 01 33 33 34 00 00`` shows ``..A.334..``, revealing the ``A334``
    that a "binary data" summary alone would hide. Returns ``None`` when no byte
    is printable, where an all-dots gutter would be pure noise.
    """
    if data is None:
        return None
    try:
        b = bytes(data)
    except Exception:
        return None
    if not any(0x20 <= c <= 0x7E for c in b):
        return None
    return "".join(chr(c) if 0x20 <= c <= 0x7E else "." for c in b)


def show_value(data: Any, label: str = "") -> None:
    """Print a characteristic value as hex plus an honest interpretation.

    Printable text is shown as ``Text:``. Otherwise the value gets an
    ``Int:``/``Data:`` summary from :func:`describe_value`, and, whenever it
    contains any readable ASCII, an ``ASCII:`` hexdump gutter from
    :func:`ascii_gutter` so embedded text (a model or firmware string buried in a
    binary field) is not lost behind the summary.
    """

    def line(field: str, value: str) -> None:
        # Pad the label so every value column lines up, longest label ("ASCII:").
        row = f"{field:<6} {value}"
        console.print(f"  {label}{row}" if label else f"  {row}")

    line("Hex:", fmt_bytes(data))
    text = decode_bytes(data)
    if text:
        line("Text:", text)
        return
    described = describe_value(data)
    if described is None:
        return
    # A fixed-width integer gets an "Int:" label; everything else is just data.
    field = "Int:" if described.startswith(tuple("0123456789")) else "Data:"
    line(field, described)
    gutter = ascii_gutter(data)
    if gutter is not None:
        line("ASCII:", gutter)


#: Canonical display order for the GATT characteristic properties we surface.
#: Any vendor or extended-property flags outside this set are not shown.
DISPLAYED_PROPERTIES = (
    "broadcast",
    "read",
    "write-without-response",
    "write",
    "notify",
    "indicate",
)


def format_properties(props, empty: str = "—") -> str:
    """Render a characteristic's property set in canonical order, Title-Cased.

    Only the properties in :data:`DISPLAYED_PROPERTIES` are shown, each with its
    hyphen turned to a space and title-cased (``"write-without-response"`` ->
    ``"Write Without Response"``). Returns *empty* when none are present. This is
    the single formatter behind every characteristic table in the toolkit.
    """
    present = set(props)
    ordered = [p.replace("-", " ").title() for p in DISPLAYED_PROPERTIES if p in present]
    return ", ".join(ordered) if ordered else empty


#: Standard Bluetooth ATT error codes (Core Spec Vol 3, Part F, 3.4.1.1) that a
#: peripheral returns to reject a request. Codes outside this table, including the
#: 0x80-0x9F application range and the 0xE0-0xFF profile range, are vendor defined;
#: a locked-down consumer device commonly returns one of those to mean the same
#: thing as "authentication required", that is, pair with me first.
ATT_ERROR_NAMES = {
    0x01: "invalid handle",
    0x02: "read not permitted",
    0x03: "write not permitted",
    0x04: "invalid request",
    0x05: "authentication required",
    0x06: "request not supported",
    0x07: "invalid offset",
    0x08: "authorization required",
    0x09: "prepare queue full",
    0x0A: "attribute not found",
    0x0B: "attribute not long",
    0x0C: "encryption key size too short",
    0x0D: "invalid value length",
    0x0E: "unlikely error",
    0x0F: "encryption required",
    0x10: "unsupported group type",
    0x11: "insufficient resources",
    0x12: "database out of sync",
    0x13: "value not allowed",
}

#: Standard ATT codes that mean the device understood the request and chose to
#: refuse it on permission or security grounds, rather than a transport or tooling
#: fault. The vendor ranges above are treated the same way by :func:`is_gatt_refusal`.
_ATT_REFUSAL_CODES = frozenset({0x02, 0x03, 0x05, 0x08, 0x0C, 0x0F})


def gatt_error_code(exc: BaseException) -> int | None:
    """Return the ATT error code carried by a bleak GATT exception, or None.

    bleak exposes the code as ``exc.code`` on most backends; on some it only
    appears as the first element of ``exc.args``. This checks both.
    """
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code
    args = getattr(exc, "args", ())
    if args and isinstance(args[0], int):
        return args[0]
    return None


def is_gatt_refusal(exc: BaseException) -> bool:
    """True when *exc* is the device deliberately refusing a read or write.

    A refusal is a normal answer from a device that wants pairing or has a
    characteristic locked down, so callers report it as information rather than as
    a tool error. Covers the standard permission and security ATT codes and the
    vendor code ranges that consumer devices return to mean the same thing.
    """
    code = gatt_error_code(exc)
    if code is None:
        return False
    return code in _ATT_REFUSAL_CODES or 0x80 <= code <= 0x9F or 0xE0 <= code <= 0xFF


def describe_gatt_error(exc: BaseException) -> str:
    """Render a GATT read or write failure as a short, plain reason.

    Standard ATT codes become their spec name. Vendor codes (the 0x80-0x9F and
    0xE0-0xFF ranges) are reported as the device declining the request, which on a
    consumer device almost always means it wants pairing or a vendor handshake
    first. Anything without a code falls back to the exception's own message.
    """
    code = gatt_error_code(exc)
    if code is None:
        return str(exc) or type(exc).__name__
    name = ATT_ERROR_NAMES.get(code)
    if name is not None:
        return f"{name} (0x{code:02X})"
    if 0x80 <= code <= 0x9F or 0xE0 <= code <= 0xFF:
        return f"device declined, likely needs pairing (0x{code:02X})"
    return f"device declined (0x{code:02X})"


def uuid16_from_128(uuid_128: str) -> str | None:
    """Reduce a 128-bit UUID to its 16-bit form, if it is a Bluetooth SIG base UUID.

    Accepts 16-bit, 32-bit or 128-bit input. Returns the lowercase 16-bit hex
    string (no ``0x`` prefix), or None if *uuid_128* is not a SIG base UUID.

    >>> uuid16_from_128("0000180f-0000-1000-8000-00805f9b34fb")
    '180f'
    >>> uuid16_from_128("180F")
    '180f'
    >>> uuid16_from_128("12345678-0000-1234-1234-1234567890ab") is None
    True
    """
    try:
        normalized = normalize_uuid_str(str(uuid_128).strip())
    except (AttributeError, TypeError, ValueError):
        return None
    prefix, _, suffix = normalized.partition("-")
    if suffix != BASE_UUID_SUFFIX:
        return None
    hex_16 = prefix[4:]
    return hex_16 if len(hex_16) == 4 else None


def short_uuid(uuid_128: str) -> str:
    """Render a UUID compactly: '180f' for SIG base UUIDs, else the full string."""
    hex_16 = uuid16_from_128(uuid_128)
    return hex_16 if hex_16 is not None else str(uuid_128)


def uuid_name(uuid: Any, default: str = "") -> str:
    """Human-readable Bluetooth SIG/vendor name for a UUID, or *default*.

    Wraps bleak's assigned-numbers table (the same one that backs a
    characteristic's ``.description``). bleak returns the literal "Unknown" for a
    UUID it has no name for; this returns *default* instead, so a caller can show
    its own placeholder rather than the word "Unknown".

    >>> uuid_name("180f")
    'Battery Service'
    >>> uuid_name("2902")
    'Client Characteristic Configuration'
    >>> uuid_name("12345678-1234-1234-1234-1234567890ab")
    ''
    >>> uuid_name("12345678-1234-1234-1234-1234567890ab", "—")
    '—'
    """
    try:
        name = uuidstr_to_str(str(uuid))
    except (AttributeError, TypeError, ValueError):
        return default
    return default if not name or name == "Unknown" else name


def user_config_dir() -> Path:
    """Per-user WAMBLE config directory (targets, identities)."""
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "wamble"


def user_data_dir() -> Path:
    """Per-user WAMBLE data directory (captures and other generated files)."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "wamble"


def targets_path() -> Path:
    """Location of the saved device-target profiles file.

    Overridable with ``$WAMBLE_TARGETS`` (which the tests use). Otherwise it is
    ``$XDG_CONFIG_HOME/wamble/targets.json`` (``~/.config/wamble/targets.json``
    by default) on macOS and Linux, and ``%APPDATA%\\wamble\\targets.json`` on
    Windows.
    """
    override = os.environ.get("WAMBLE_TARGETS")
    if override:
        return Path(override)
    return user_config_dir() / "targets.json"


def bundled_captures_path() -> Path:
    """Legacy in-tree captures directory shipped next to the exploit scripts."""
    return Path(__file__).resolve().parent / "exploits" / "captures"


def captures_path() -> Path:
    """Location of exploit JSON captures.

    Overridable with ``$WAMBLE_CAPTURES``. Otherwise captures live in the
    per-user data directory (``~/.local/share/wamble/captures`` on macOS and
    Linux, ``%LOCALAPPDATA%\\wamble\\captures`` on Windows), matching the
    per-user layout of :func:`targets_path`.
    """
    override = os.environ.get("WAMBLE_CAPTURES")
    if override:
        return Path(override)
    return user_data_dir() / "captures"


def capture_search_dirs() -> list[Path]:
    """Directories to search for capture files, newest layout first.

    The per-user directory is preferred. The legacy bundled directory is kept
    so captures written by older WAMBLE versions remain visible.
    """
    primary = captures_path()
    dirs = [primary]
    bundled = bundled_captures_path()
    try:
        same = bundled.resolve() == primary.resolve()
    except OSError:
        same = bundled == primary
    if not same:
        dirs.append(bundled)
    return dirs


def load_targets(path: Path | None = None) -> dict[str, str]:
    """Return the saved ``alias -> identifier`` map, or ``{}`` if none is saved.

    A missing or unreadable file, or one whose contents are not a JSON object,
    yields an empty map rather than an error, so a corrupt file never stops a
    tool from running. Only string values are kept.
    """
    path = path or targets_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, str)}


def save_targets(targets: dict[str, str], path: Path | None = None) -> None:
    """Write the ``alias -> identifier`` map, creating the parent directory."""
    path = path or targets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(targets, f, indent=2, sort_keys=True)


def resolve_target(identifier: str, path: Path | None = None) -> str:
    """Expand a saved ``@alias`` to its identifier; pass anything else through.

    A leading ``@`` marks a saved target name (see :func:`targets_path`). An
    unknown alias is returned unchanged, so the caller's own "not found"
    handling still applies.

    >>> resolve_target("Living Room")
    'Living Room'
    """
    text = str(identifier)
    if not text.startswith("@"):
        return text
    return load_targets(path).get(text[1:], text)


def identities_path() -> Path:
    """Location of the learned-identity cache file.

    This cache remembers what a device turned out to be once ``wamble-enum`` has
    connected to it and read its real name from the Device Information Service,
    so a later scan can label an otherwise ``(unnamed)`` device with what it was
    enumerated as. It lives next to the targets file (see :func:`targets_path`):
    ``identities.json`` in the same directory, overridable with
    ``$WAMBLE_IDENTITIES`` (which the tests use).
    """
    override = os.environ.get("WAMBLE_IDENTITIES")
    if override:
        return Path(override)
    return targets_path().with_name("identities.json")


def load_identities(path: Path | None = None) -> dict[str, str]:
    """Return the saved ``address -> learned name`` map, or ``{}`` if none.

    A missing, unreadable, or non-object file yields an empty map rather than an
    error, so a corrupt cache never stops a scan from running. Only string values
    are kept.
    """
    path = path or identities_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, str)}


def _advertised_name_key(advertised_name: str) -> str:
    """Cache key for a stable advertised name, used when the address may rotate."""
    return f"name:{advertised_name.strip().casefold()}"


def learned_identity(
    address: str,
    advertised_name: str = "",
    path: Path | None = None,
) -> str:
    """Return the name a past enumeration learned for this device, or ``""``.

    Looks up *address* first. On macOS the CoreBluetooth UUID in *address*
    changes across reboots, so a miss then tries the advertised name when one
    was stored. Devices that advertise no name still cannot be re-identified
    after a UUID rotation; that limit is documented in the README.
    """
    identities = load_identities(path)
    found = identities.get(str(address), "")
    if found:
        return found
    name = (advertised_name or "").strip()
    if name and name != "(unnamed)":
        return identities.get(_advertised_name_key(name), "")
    return ""


def remember_identity(
    address: str,
    name: str,
    path: Path | None = None,
    *,
    advertised_name: str = "",
) -> None:
    """Record that *address* was enumerated as *name*.

    A blank name, or one that repeats what is already stored, is a no-op so the
    cache file is only rewritten when it actually changes.

    When *advertised_name* is a non-empty stable name, it is also stored as a
    secondary key so a later scan can recover the learned identity after a
    macOS CoreBluetooth UUID rotation. Two devices that share an advertised
    name will collide on that secondary key; the address key still wins when
    it matches.
    """
    address = str(address)
    name = name.strip()
    if not name:
        return
    path = path or identities_path()
    identities = load_identities(path)
    advertised = (advertised_name or "").strip()
    name_key = _advertised_name_key(advertised) if advertised and advertised != "(unnamed)" else ""
    unchanged = identities.get(address) == name and (
        not name_key or identities.get(name_key) == name
    )
    if unchanged:
        return
    identities[address] = name
    if name_key:
        identities[name_key] = name
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(identities, f, indent=2, sort_keys=True)


def scan_address_kind(platform: str | None = None) -> str:
    """How this OS reports ``BLEDevice.address``: a MAC, or a CoreBluetooth UUID."""
    platform = sys.platform if platform is None else platform
    return "corebluetooth-uuid" if platform == "darwin" else "mac"


def advertised_scan_name(record: dict) -> str:
    """The advertised name from a scan JSON record, or ``""`` when unnamed."""
    for key in ("name", "local_name"):
        value = str(record.get(key) or "").strip()
        if value and value != "(unnamed)":
            return value
    return ""


def preferred_scan_target(
    record: dict,
    records: list[dict],
    targets: dict[str, str] | None = None,
) -> str:
    """Pick a reconnectable identifier for a cached scan row.

    Preference, strongest first:

    1. a saved ``@alias`` whose identifier uniquely matches this row;
    2. the advertised name, when it is non-empty and unique in *records*;
    3. the raw address (a MAC on Windows, a CoreBluetooth UUID on macOS).
    """
    address = str(record.get("address") or "").strip()
    advertised = advertised_scan_name(record)
    targets = load_targets() if targets is None else targets

    def _row_matches(ident: str, row: dict) -> bool:
        needle = ident.strip().casefold()
        if not needle:
            return False
        row_addr = str(row.get("address") or "").strip().casefold()
        if needle == row_addr:
            return True
        row_name = advertised_scan_name(row).casefold()
        return bool(row_name) and needle in row_name

    alias_hits = [
        alias
        for alias, ident in targets.items()
        if _row_matches(ident, record)
        and sum(1 for row in records if _row_matches(ident, row)) == 1
    ]
    if len(alias_hits) == 1:
        return f"@{alias_hits[0]}"

    if advertised:
        same = [
            row for row in records if advertised_scan_name(row).casefold() == advertised.casefold()
        ]
        if len(same) == 1:
            return advertised
    return address


def bluetooth_unavailable_hint(platform: str | None = None) -> str:
    """OS-specific advice when the Bluetooth adapter cannot be used."""
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        return (
            "Turn Bluetooth on, and allow it for this terminal under "
            "System Settings > Privacy & Security > Bluetooth."
        )
    if platform.startswith("win"):
        return (
            "Turn Bluetooth on in Settings > Bluetooth & devices, and allow "
            "this app to use Bluetooth."
        )
    return "Turn Bluetooth on and make sure this process can access the adapter."


def is_bluetooth_unavailable(exc: BaseException) -> bool:
    """True when *exc* means the OS Bluetooth stack cannot be used.

    Prefers ``bleak.exc.BleakBluetoothNotAvailableError`` (bleak 2+). Older
    bleak builds, and wrapped errors, are recognised by type name and by a
    small set of adapter-unavailable messages.
    """
    try:
        from bleak.exc import BleakBluetoothNotAvailableError
    except ImportError:  # pragma: no cover - bleak>=3 always ships this
        BleakBluetoothNotAvailableError = ()  # type: ignore[misc, assignment]
    if BleakBluetoothNotAvailableError and isinstance(exc, BleakBluetoothNotAvailableError):
        return True
    if type(exc).__name__ == "BleakBluetoothNotAvailableError":
        return True
    text = str(exc).casefold()
    needles = (
        "bluetooth device is turned off",
        "bluetooth is not available",
        "bluetooth adapter is not available",
        "no bluetooth adapter",
        "could not find bluetooth",
    )
    return any(needle in text for needle in needles)


def report_bluetooth_unavailable(exc: BaseException | None = None) -> None:
    """Print a concise Bluetooth-unavailable hint and exit with code 1."""
    detail = ""
    if exc is not None:
        reason = getattr(exc, "reason", None)
        detail = f" ({reason.name})" if reason is not None and hasattr(reason, "name") else ""
        if not detail and str(exc):
            detail = f" ({exc})"
    console.print(f"[red]Bluetooth is unavailable{detail}.[/red]")
    console.print(f"[yellow]{bluetooth_unavailable_hint()}[/yellow]")
    sys.exit(1)


def exit_if_bluetooth_unavailable(exc: BaseException) -> None:
    """Exit cleanly when *exc* is a Bluetooth-unavailable error; otherwise return."""
    if is_bluetooth_unavailable(exc):
        report_bluetooth_unavailable(exc)


def client_backend_kwargs(*, uncached: bool = False) -> dict[str, Any]:
    """Backend kwargs for :class:`BleakClient`.

    On Windows, ``--uncached`` passes ``winrt={"use_cached_services": False}``
    so a stale OS GATT cache is bypassed. Other platforms ignore the flag.
    """
    if uncached and sys.platform.startswith("win"):
        return {"winrt": {"use_cached_services": False}}
    return {}


async def find_device(
    identifier: str,
    timeout: float = 15.0,
    *,
    callback: Callable[[BLEDevice, Any], None] | None = None,
) -> BLEDevice | None:
    """Scan for a BLE device by address or name, returning as soon as it matches.

    *identifier* is matched case-insensitively against the device address and
    then as a substring of the advertised local name.

    Returns the BLEDevice on first match, or None if *timeout* elapses first.
    If *callback* is given it is invoked for every device seen before the match.

    Note:
        On Windows (and Linux) ``BLEDevice.address`` is the peripheral's real
        Bluetooth MAC, so either the address or a name substring works. On macOS
        it is a CoreBluetooth-generated UUID scoped to this Mac, not the real
        MAC, and it changes between reboots, so prefer a name substring there.
    """
    # Expand a saved "@alias" to the real name or address before matching, so
    # every connecting tool accepts a target profile with no extra work.
    identifier = resolve_target(identifier)
    # Strip surrounding whitespace: an address pasted from a wrapped table cell
    # or a shell prompt often carries a leading/trailing space or newline, which
    # would otherwise defeat the exact address comparison below.
    needle = str(identifier).strip().casefold()

    def _matches(device: BLEDevice, adv: Any) -> bool:
        if needle == str(device.address).strip().casefold():
            return True
        name = (device.name or adv.local_name or "").casefold()
        return bool(needle) and needle in name

    scanner = BleakScanner()
    try:
        async with scanner:
            async with asyncio.timeout(timeout):
                async for device, adv in scanner.advertisement_data():
                    if callback is not None:
                        callback(device, adv)
                    if _matches(device, adv):
                        return device
    except TimeoutError:
        pass
    except Exception as exc:
        exit_if_bluetooth_unavailable(exc)
        raise
    return None


async def _connect_once(
    identifier: str,
    scan_timeout: float,
    connect_timeout: float,
    *,
    background: bool,
    uncached: bool,
) -> BleakClient | None:
    """One scan-and-connect attempt. See :func:`connect`."""
    device = await find_device(identifier, scan_timeout)
    if device is None:
        console.print(f"[red]Device '{identifier}' not found.[/red]")
        return None

    console.print(f"[green]Found device: {device.name!r} [{device.address}][/green]")
    try:
        client = BleakClient(device, **client_backend_kwargs(uncached=uncached))
        await client.connect(timeout=connect_timeout)
        if background:
            return client
        # Verify connection
        if not client.is_connected:
            console.print("[red]Connection not confirmed.[/red]")
            return None
        console.print("[green]Connected.[/green]")
        return client
    except TimeoutError:
        console.print(
            f"[red]Connection timed out after {connect_timeout:g}s. The device may be "
            f"out of range, already connected elsewhere, or not accepting connections.[/red]"
        )
        return None
    except Exception as exc:
        exit_if_bluetooth_unavailable(exc)
        # bleak error messages are usually descriptive; fall back to the type name
        # for the rare one that stringifies to empty.
        console.print(f"[red]Connection failed: {exc or type(exc).__name__}[/red]")
        return None


async def connect(
    identifier: str,
    scan_timeout: float = 15.0,
    connect_timeout: float = 30.0,
    *,
    background: bool = False,
    uncached: bool = False,
    retries: int = 0,
) -> BleakClient | None:
    """Connect to a BLE device identified by address or name.

    Returns a BleakClient on success, or None on failure.

    *uncached*: on Windows, bypass the OS GATT service cache (see
    :func:`client_backend_kwargs`).
    *retries*: extra attempts after a failed scan or connect, with exponential
    backoff (1s, 2s, 4s, … capped at 8s). ``0`` keeps the historical single try.
    """
    attempts = max(0, int(retries)) + 1
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            delay = min(2 ** (attempt - 2), 8.0)
            console.print(
                f"[yellow]Retrying connection ({attempt}/{attempts}) in {delay:g}s...[/yellow]"
            )
            await asyncio.sleep(delay)
        client = await _connect_once(
            identifier,
            scan_timeout,
            connect_timeout,
            background=background,
            uncached=uncached,
        )
        if client is not None:
            return client
    return None


def connection_kwargs(args: Any) -> dict[str, Any]:
    """Keyword arguments for :func:`connect` taken from a parsed CLI namespace."""
    return {
        "uncached": bool(getattr(args, "uncached", False)),
        "retries": int(getattr(args, "retries", 0) or 0),
    }


def add_connection_args(parser, *, scan_default: float = 15, connect_default: float = 30) -> None:
    """Add the standard ``--scan-timeout`` and ``--connect-timeout`` options.

    Every connecting tool takes the same two options, so defining them in one
    place keeps their names, defaults, and help text identical across the toolkit.
    """
    parser.add_argument(
        "--scan-timeout",
        type=float,
        default=scan_default,
        help=f"Seconds to scan for the device (default: {scan_default:g})",
    )
    parser.add_argument(
        "--connect-timeout",
        type=float,
        default=connect_default,
        help=f"Seconds to wait for the connection (default: {connect_default:g})",
    )
    parser.add_argument(
        "--uncached",
        action="store_true",
        help=(
            "On Windows, bypass the OS GATT service cache "
            "(winrt use_cached_services=False) so a stale table is re-read"
        ),
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=0,
        metavar="N",
        help="Retry a failed scan/connect this many extra times, with backoff (default: 0)",
    )


def enumerate_services(client: BleakClient) -> list:
    """Return a flat list of (service, characteristics_dict) tuples.

    Each characteristics_dict maps uuid -> characteristic object for quick lookup.
    """
    results = []
    for service in client.services:
        chars = {}
        for ch in service.characteristics:
            chars[ch.uuid] = ch
        results.append((service, chars))
    return results


def find_characteristic(
    client: BleakClient,
    specifier: str,
    *,
    by: str = "uuid",
) -> Any | None:
    """Find a characteristic by handle, UUID substring, or property name.

    *specifier*: matched case-insensitively against characteristic UUIDs, or
    resolved as a handle when it is all digits or ``0x``-prefixed hex.  Use
    "readable" to find all characteristics with the ``read`` property,
    "writable" for write, "notify" for notify, "indicate" for indicate.
    *by*: "uuid" (default) or "property".

    Note:
        ``by="property"`` still returns a *list*; the other modes return a
        single characteristic or ``None``.
    """
    # Imported here, not at module scope: wamble.gatt imports short_uuid from
    # this module, so a top-level import would be circular.
    from wamble.gatt import is_descriptor, resolve_target

    if by == "property":
        prop = str(specifier).lower()  # "read", "write", "notify", "indicate", etc.
        matching = [
            ch
            for _svc, chars in enumerate_services(client)
            for ch in chars.values()
            if prop in ch.properties
        ]
        return matching or None

    found = resolve_target(client, specifier)
    if found is None or is_descriptor(found):
        return None
    return found


def find_descriptor(
    char: Any,
    specifier: str = "",
) -> Any | None:
    """Find a descriptor on a characteristic by UUID substring or handle.

    With no *specifier*, returns the characteristic's first descriptor.
    A handle-shaped *specifier* is matched against ``desc.handle`` first, then
    as a UUID substring.
    """
    from wamble.gatt import as_handle

    if not specifier:
        descriptors = char.descriptors
        return descriptors[0] if descriptors else None

    text = str(specifier).strip()
    needle = text.casefold()
    handle = as_handle(text)
    if handle is not None:
        for desc in char.descriptors:
            if desc.handle == handle:
                return desc

    for desc in char.descriptors:
        if needle in str(desc.uuid).casefold():
            return desc
    return None


class GATTTableBuilder:
    """Build a rich Table of a connected client's GATT characteristics.

    Usage:
        builder = GATTTableBuilder(title="GATT Attributes")
        builder.add_services(client)
        console.print(builder.build())
    """

    def __init__(self, title: str = "GATT Services", header_style: str = "bold cyan"):
        self.title = title
        self.header_style = header_style
        self._services: list = []

    @property
    def services(self) -> list:
        """The (service, characteristics_dict) pairs loaded by :meth:`add_services`."""
        return self._services

    def add_services(self, client: BleakClient) -> "GATTTableBuilder":
        """Populate from a connected BleakClient."""
        self._services = enumerate_services(client)
        return self

    def build(self) -> Table:
        """Render the loaded characteristics as a rich Table.

        Safe to call more than once; rows are rebuilt from scratch each call.
        """
        table = Table(title=self.title, header_style=self.header_style)
        table.add_column("Service", style="cyan", no_wrap=True)
        table.add_column("UUID", style="magenta", no_wrap=True)
        table.add_column("Name", style="blue", overflow="fold")
        table.add_column("Handle", justify="right", style="dim")
        table.add_column("Properties", justify="center", style="green")

        for _svc, chars in self._services:
            for ch in chars.values():
                table.add_row(
                    short_uuid(_svc.uuid),
                    short_uuid(ch.uuid),
                    uuid_name(ch.uuid, "—"),
                    str(ch.handle),
                    format_properties(ch.properties),
                )
        return table


def print_services_table(client: BleakClient) -> None:
    """Print just the services: UUID, handle, description and characteristic count."""
    table = Table(title="GATT Services", header_style="bold cyan")
    # One UUID column via short_uuid: compact "1800" for SIG services, full
    # 128-bit for vendor ones. Two UUID columns would crowd out the rest.
    table.add_column("UUID", style="cyan", no_wrap=True)
    table.add_column("Handle", justify="right", style="dim")
    table.add_column("Description", style="blue", overflow="fold")
    table.add_column("Chars", justify="right", style="green")

    count = 0
    for service in client.services:
        table.add_row(
            short_uuid(service.uuid),
            str(getattr(service, "handle", "—")),
            uuid_name(service.uuid, "—"),
            str(len(service.characteristics)),
        )
        count += 1
    if count:
        console.print(table)
    else:
        console.print("[dim]No services exposed.[/dim]")


def print_characteristics_table(client: BleakClient) -> None:
    """Print just the characteristics table."""
    builder = GATTTableBuilder(title="GATT Characteristics")
    builder.add_services(client)
    console.print(builder.build())


def print_descriptors_table(client: BleakClient) -> None:
    """Print just the descriptors table, or a note when there are none."""
    desc_table = Table(title="GATT Descriptors", header_style="bold cyan")
    desc_table.add_column("Characteristic", style="cyan", no_wrap=True)
    desc_table.add_column("Descriptor", style="magenta", no_wrap=True)
    desc_table.add_column("Name", style="blue", overflow="fold")
    desc_table.add_column("Handle", justify="right", style="dim")

    rows = 0
    for _svc, chars in enumerate_services(client):
        for ch in chars.values():
            for desc in ch.descriptors:
                desc_table.add_row(
                    short_uuid(ch.uuid),
                    short_uuid(desc.uuid),
                    uuid_name(desc.uuid, "—"),
                    str(desc.handle),
                )
                rows += 1

    if rows:
        console.print(desc_table)
    else:
        console.print("[dim]No descriptors exposed.[/dim]")


def print_gatt_tables(client: BleakClient) -> None:
    """Print a connected client's full GATT tree: characteristics, then descriptors.

    Used by the CTF client's ``enum`` to show the complete picture at once.
    """
    print_characteristics_table(client)
    print_descriptors_table(client)


async def read_gatt_char(client: BleakClient, uuid_or_handle: str | int) -> Any:
    """Read a characteristic value by UUID or handle, with pretty printing.

    Returns the raw bytes value.
    """
    ch = find_characteristic(client, str(uuid_or_handle), by="uuid")
    if ch is None:
        raise RuntimeError(f"Characteristic {uuid_or_handle!r} not found")
    return await client.read_gatt_char(ch)


async def write_gatt_char(
    client: BleakClient,
    uuid_or_handle: str | int,
    data: bytes | str,
    without_response: bool = False,
) -> None:
    """Write data to a characteristic.

    *without_response*: use WRITE without response (default False → WRITE with response).
    """
    ch = find_characteristic(client, str(uuid_or_handle), by="uuid")
    if ch is None:
        raise RuntimeError(f"Characteristic {uuid_or_handle!r} not found")
    data_bytes = bytes(data) if not isinstance(data, bytes) else data
    await client.write_gatt_char(ch, data_bytes, response=not without_response)


def parse_advertisement_data(adv: Any) -> dict:
    """Extract display-ready fields from a bleak AdvertisementData.

    Returns a dict with keys ``local_name``, ``service_uuids`` (list of compact
    UUID strings), ``manufacturer`` (a ``"0xCOMPANY: bytes"`` string covering
    every manufacturer block, or "") and ``service_data`` (maps compact UUID
    string -> hex string).
    """
    result = {
        "local_name": adv.local_name or "",
        "service_uuids": [short_uuid(u) for u in (adv.service_uuids or [])],
        "manufacturer": "",
        "service_data": {},
    }

    # manufacturer_data maps Bluetooth SIG company identifier -> payload.
    # Apple is 0x004C, which is the interesting one for iBeacon/AirDrop-style
    # devices, so keep the company id rather than dumping the bytes alone.
    parts = []
    for company_id, data in (adv.manufacturer_data or {}).items():
        parts.append(f"0x{int(company_id):04X}: {fmt_bytes(data)}")
    result["manufacturer"] = "; ".join(parts)

    for uuid, data in (adv.service_data or {}).items():
        result["service_data"][short_uuid(uuid)] = fmt_bytes(data)

    return result


__all__ = [
    "ATT_ERROR_NAMES",
    "BASE_UUID_SUFFIX",
    "DISPLAYED_PROPERTIES",
    "GATTTableBuilder",
    "add_connection_args",
    "advertised_scan_name",
    "ascii_gutter",
    "bluetooth_unavailable_hint",
    "bundled_captures_path",
    "capture_search_dirs",
    "captures_path",
    "client_backend_kwargs",
    "connect",
    "connection_kwargs",
    "decode_bytes",
    "describe_gatt_error",
    "describe_value",
    "enumerate_services",
    "exit_if_bluetooth_unavailable",
    "find_characteristic",
    "find_descriptor",
    "find_device",
    "fmt_bytes",
    "format_properties",
    "gatt_error_code",
    "identities_path",
    "is_bluetooth_unavailable",
    "is_gatt_refusal",
    "learned_identity",
    "load_identities",
    "load_targets",
    "parse_advertisement_data",
    "preferred_scan_target",
    "print_characteristics_table",
    "print_descriptors_table",
    "print_gatt_tables",
    "print_services_table",
    "read_gatt_char",
    "remember_identity",
    "report_bluetooth_unavailable",
    "resolve_target",
    "save_targets",
    "scan_address_kind",
    "short_uuid",
    "show_value",
    "targets_path",
    "user_config_dir",
    "user_data_dir",
    "uuid16_from_128",
    "uuid_name",
    "write_gatt_char",
]
