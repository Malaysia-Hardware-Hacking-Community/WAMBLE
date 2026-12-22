"""Interactive GATT dispatch: descriptors, ASCII writes, read offsets."""

from types import SimpleNamespace

import pytest

from wamble.interactive import _dispatch, _slice_offset


def test_slice_offset():
    assert _slice_offset(b"abcd", 2) == b"cd"
    with pytest.raises(ValueError, match="offset"):
        _slice_offset(b"ab", 3)


@pytest.mark.asyncio
async def test_read_descriptor(gatt_env):
    client = gatt_env.client
    client.responses[("desc", gatt_env.config_desc.handle)] = b"\x01\x00"
    args = SimpleNamespace(connect_timeout=1, _quoted=[False, False])
    await _dispatch(client, ["read", str(gatt_env.config_desc.handle)], {}, args)
    assert any(call[0] == "read_gatt_descriptor" for call in client.calls)


@pytest.mark.asyncio
async def test_write_ascii_quoted(gatt_env):
    client = gatt_env.client
    args = SimpleNamespace(connect_timeout=1)
    parts = [("write-req", False), (str(gatt_env.writable_char.handle), False), ("Hi", True)]
    await _dispatch(client, parts, {}, args)
    writes = [call for call in client.calls if call[0] == "write_gatt_char"]
    assert writes
    assert writes[0][2] == b"Hi"


@pytest.mark.asyncio
async def test_read_with_offset(gatt_env):
    client = gatt_env.client
    client.responses[("char", gatt_env.battery_char.handle)] = b"\x00\x64"
    args = SimpleNamespace(connect_timeout=1)
    await _dispatch(client, ["read", str(gatt_env.battery_char.handle), "1"], {}, args)
    assert any(call[0] == "read_gatt_char" for call in client.calls)
