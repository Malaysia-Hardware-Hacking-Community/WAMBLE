#!/usr/bin/env python3
"""Real-hardware smoke test for WAMBLE on Windows and macOS.

Exercises adapter discovery, a short scan, and optional read-only connect/read
against an owned test device. Never writes.

```
python scripts/hardware_smoke_test.py
WAMBLE_SMOKE_DEVICE="My Device" python scripts/hardware_smoke_test.py
```

Exit codes: 0 success or skipped (no adapter / no device requested), 1 failure.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from wamble.common import (
    bluetooth_unavailable_hint,
    connect,
    is_bluetooth_unavailable,
    scan_address_kind,
)
from wamble.scan import build_device_record


async def scan(timeout: float) -> list[dict]:
    from bleak import BleakScanner

    found: dict = {}

    def _cb(device, adv) -> None:
        found[device.address] = (device, adv)

    scanner = BleakScanner(detection_callback=_cb)
    async with scanner:
        await asyncio.sleep(timeout)
    return [build_device_record(address, device, adv) for address, (device, adv) in found.items()]


async def read_only_connect(target: str) -> None:
    client = await connect(target, scan_timeout=10, connect_timeout=20, retries=1)
    if client is None:
        raise RuntimeError(f"could not connect to {target!r}")
    try:
        readable = [
            ch
            for service in client.services
            for ch in service.characteristics
            if "read" in ch.properties
        ]
        if not readable:
            print("connected; device exposes no readable characteristic")
            return
        char = readable[0]
        value = await client.read_gatt_char(char)
        print(f"read {char.uuid} handle {char.handle}: {bytes(value).hex() or '(empty)'}")
    finally:
        if client.is_connected:
            await client.disconnect()


async def run(timeout: float, device: str | None) -> int:
    print(f"address kind: {scan_address_kind()}")
    try:
        records = await scan(timeout)
    except Exception as exc:
        missing_stack = isinstance(exc, FileNotFoundError) or "No such file" in str(exc)
        if is_bluetooth_unavailable(exc) or missing_stack:
            print(f"Bluetooth unavailable: {exc}")
            print(bluetooth_unavailable_hint())
            return 0
        print(f"scan failed: {exc}")
        return 1
    print(f"scan saw {len(records)} device(s)")
    for record in records[:10]:
        print(f"  {record.get('display') or record.get('name')} [{record.get('address')}]")
    target = device or os.environ.get("WAMBLE_SMOKE_DEVICE")
    if not target:
        print("no WAMBLE_SMOKE_DEVICE set; skipping connect/read")
        return 0
    try:
        await read_only_connect(target)
    except Exception as exc:
        print(f"connect/read failed: {exc}")
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="WAMBLE real-hardware smoke test (read-only).")
    parser.add_argument("-t", "--timeout", type=float, default=5.0, help="Scan seconds")
    parser.add_argument("-d", "--device", help="Owned test device name or address")
    args = parser.parse_args()
    try:
        code = asyncio.run(run(args.timeout, args.device))
    except KeyboardInterrupt:
        print("cancelled")
        code = 130
    sys.exit(code)


if __name__ == "__main__":
    main()
