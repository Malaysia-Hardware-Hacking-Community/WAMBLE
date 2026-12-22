"""Retry/backoff behaviour of ``common.connect`` without a real adapter."""

import pytest

from wamble import common


@pytest.mark.asyncio
async def test_connect_retries_until_success(monkeypatch):
    calls = {"n": 0}

    async def fake_once(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            return None
        return object()

    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(common, "_connect_once", fake_once)
    monkeypatch.setattr(common.asyncio, "sleep", fake_sleep)
    client = await common.connect("Device", retries=3)
    assert client is not None
    assert calls["n"] == 3
    assert sleeps == [1.0, 2.0]


@pytest.mark.asyncio
async def test_connect_default_is_single_attempt(monkeypatch):
    calls = {"n": 0}

    async def fake_once(*args, **kwargs):
        calls["n"] += 1
        return

    monkeypatch.setattr(common, "_connect_once", fake_once)
    assert await common.connect("Device") is None
    assert calls["n"] == 1
