"""전용 저장소의 실패 격리와 자료 노출 경계. 외부 서버를 사용하지 않는다."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from app.services import transport_valkey as vk


class Memory:
    def __init__(self):
        self.data = {}
        self.commands = []
        self.calls = 0

    def pipeline(self, *, transaction):
        assert not transaction
        return self

    async def __aenter__(self):
        self.commands = []
        return self

    async def __aexit__(self, *args):
        pass

    def getrange(self, key, begin, end):
        self.commands.append(self.data.get(key, b"")[begin:end + 1])

    def set(self, key, value, *, ex, nx):
        assert ex == vk.TTL and nx
        self.data.setdefault(key, value)

    async def execute(self):
        self.calls += 1
        return self.commands


async def test_optional_local_only(test_settings):
    assert vk.open_store(test_settings) is None
    test_settings.transport_valkey_password = SecretStr("synthetic")
    for endpoint in ("example.invalid:12304", "127.0.0.1:12304/0?db=1", "127.0.0.1:12305",
                     "other:different@127.0.0.1:12304", ":wrong@127.0.0.1:12304"):
        test_settings.transport_valkey_url = SecretStr("redis://" + endpoint)
        assert vk.open_store(test_settings) is None
    test_settings.transport_valkey_url = SecretStr("redis://127.0.0.1:12304/0")
    store = vk.open_store(test_settings)
    assert store.available
    assert "synthetic" not in repr(test_settings)
    assert "transport_valkey_url" not in test_settings.model_dump()
    assert "transport_valkey_password" not in test_settings.model_dump()
    await store.aclose()


async def test_integrity_expiry_batch_and_size(monkeypatch):
    client = Memory()
    store = vk.Store(client, b"synthetic")
    keys = [store.key("ev", f"station-{i}".encode()) for i in range(vk.BATCH + 1)]
    assert all(b"station" not in key for key in keys)
    await store.write(dict.fromkeys(keys, b"[]"))
    assert len(await store.read(keys)) == len(keys)
    assert client.calls == 4
    client.data[keys[0]] = client.data[keys[1]]
    client.data[keys[2]] += b"x"
    client.data[keys[3]] = b"x" * (vk.MAX_VALUE + 1)
    assert len(await store.read(keys)) == len(keys) - 3
    assert not await store.read(keys * vk.MAX_ROWS)
    assert not await vk.Store(client, b"rotation").read(keys)
    now = vk.time.time()
    monkeypatch.setattr(vk.time, "time", lambda: now + vk.TTL)
    assert not await store.read(keys)


async def test_outage_and_cancellation():
    client = Memory()
    client.execute = AsyncMock(side_effect=TimeoutError)
    store = vk.Store(client, b"fixture")
    assert not await store.read([b"a"])
    await store.write({b"a": b"[]"})
    assert not store.available and client.execute.await_count == 1
    store = vk.Store(client, b"fixture")
    await store.write({b"a": b"[]"})
    assert not store.available
    client.execute.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await vk.Store(client, b"fixture").read([b"a"])


def test_only_shared_api_receives_connection():
    from test_credential_key_compose import _services

    for key in ("TRANSPORT_VALKEY_URL", "TRANSPORT_VALKEY_PASSWORD"):
        targets = []
        for filename in ("docker-compose.shared.yml", "docker-compose.transport-admin.yml", "docker-compose.fuel.yml"):
            for role, service in _services(filename).items():
                assert key not in str(service.get("build"))
                if key in service.get("environment", {}):
                    targets.append((filename, role, service["environment"][key]))
        assert targets == [("docker-compose.shared.yml", "backend", "${" + key + ":-}")]
