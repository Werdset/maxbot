"""Asynchronous FSM storage with isolated bot/chat/user keys."""
import json
import heapq
import itertools
import time
from copy import deepcopy
from dataclasses import dataclass
from typing import Protocol


class State:
    def __init__(self, name=None):
        self.name, self.group_name = name, None

    def full_name(self):
        return f"{self.group_name}:{self.name}" if self.group_name else self.name

    def __repr__(self):
        return f"<State {self.full_name()}>"


class StatesGroupMeta(type):
    def __new__(mcs, name, bases, namespace):
        cls = super().__new__(mcs, name, bases, namespace)
        for key, value in namespace.items():
            if isinstance(value, State):
                value.name, value.group_name = key, name
        return cls


class StatesGroup(metaclass=StatesGroupMeta):
    pass


@dataclass(frozen=True)
class StorageKey:
    bot_id: str | int
    chat_id: int | None
    user_id: int


class BaseStorage(Protocol):
    async def set_state(self, key: StorageKey, state: State | str | None): ...
    async def get_state(self, key: StorageKey) -> str | None: ...
    async def reset_state(self, key: StorageKey): ...
    async def update_data(self, key: StorageKey, **kwargs) -> dict: ...
    async def get_data(self, key: StorageKey) -> dict: ...
    async def close(self): ...


def _state_name(state):
    return state.full_name() if isinstance(state, State) else state


def _validate_ttl(ttl):
    if ttl is not None and ttl <= 0:
        raise ValueError("ttl должен быть положительным или None")


class MemoryStorage:
    def __init__(self, ttl=None):
        _validate_ttl(ttl)
        self.ttl = ttl
        self._records = {}
        self._expirations = []
        self._sequence = itertools.count()

    def purge_expired(self):
        now = time.monotonic()
        while self._expirations and self._expirations[0][0] <= now:
            expires, _, key = heapq.heappop(self._expirations)
            record = self._records.get(key)
            if record is not None and record[2] == expires:
                del self._records[key]

    def _read(self, key):
        record = self._records.get(key)
        if record is not None and record[2] is not None and record[2] <= time.monotonic():
            del self._records[key]
            record = None
        return record or (None, {}, None)

    def _write(self, key, state, data):
        self.purge_expired()
        expires = time.monotonic() + self.ttl if self.ttl is not None else None
        self._records[key] = (state, data, expires)
        if expires is not None:
            heapq.heappush(self._expirations, (expires, next(self._sequence), key))
            # Bound stale deadlines when one key is updated repeatedly.
            if len(self._expirations) > 2 * len(self._records) + 100:
                self._expirations = [(record[2], next(self._sequence), stored_key)
                                     for stored_key, record in self._records.items()
                                     if record[2] is not None]
                heapq.heapify(self._expirations)

    async def set_state(self, key, state):
        _, data, _ = self._read(key)
        self._write(key, _state_name(state), data)

    async def get_state(self, key):
        return self._read(key)[0]

    async def reset_state(self, key):
        self._records.pop(key, None)

    async def update_data(self, key, **kwargs):
        state, data, _ = self._read(key)
        data = deepcopy(data)
        data.update(deepcopy(kwargs))
        self._write(key, state, data)
        return deepcopy(data)

    async def get_data(self, key):
        return deepcopy(self._read(key)[1])

    async def close(self):
        self._records.clear()
        self._expirations.clear()


# Kept as an import alias; storage methods are now asynchronous.
FSMStorage = MemoryStorage


class RedisStorage:
    """One Redis hash per FSM key; transactional writes refresh its shared TTL."""
    def __init__(self, client, *, ttl=None, prefix="umaxbot:fsm", owns_client=False):
        _validate_ttl(ttl)
        self.client, self.ttl, self.prefix = client, ttl, prefix
        self._owns_client = owns_client

    @classmethod
    def from_url(cls, url, **kwargs):
        try:
            from redis.asyncio import Redis
        except ImportError as exc:
            raise ImportError('Установите umaxbot[redis] для RedisStorage') from exc
        return cls(Redis.from_url(url), owns_client=True, **kwargs)

    def _key(self, key):
        # JSON prevents ambiguous key concatenation and distinguishes None from 0.
        return self.prefix + ":" + json.dumps(
            [key.bot_id, key.chat_id, key.user_id], separators=(",", ":"))

    async def _write(self, key, mapping=None, remove_state=False):
        name = self._key(key)
        async with self.client.pipeline(transaction=True) as pipe:
            if mapping:
                pipe.hset(name, mapping=mapping)
            if remove_state:
                pipe.hdel(name, "state")
            if self.ttl is not None:
                pipe.pexpire(name, max(1, int(self.ttl * 1000)))
            await pipe.execute()

    async def set_state(self, key, state):
        state = _state_name(state)
        await self._write(key, {"state": state} if state is not None else None,
                          remove_state=state is None)

    async def get_state(self, key):
        state = await self.client.hget(self._key(key), "state")
        return state.decode() if isinstance(state, bytes) else state

    async def reset_state(self, key):
        await self.client.delete(self._key(key))

    async def update_data(self, key, **kwargs):
        mapping = {"data:" + name: json.dumps(value, ensure_ascii=False) for name, value in kwargs.items()}
        await self._write(key, mapping)
        return await self.get_data(key)

    async def get_data(self, key):
        result = {}
        for name, value in (await self.client.hgetall(self._key(key))).items():
            name = name.decode() if isinstance(name, bytes) else name
            if name.startswith("data:"):
                result[name[5:]] = json.loads(value)
        return result

    async def close(self):
        if self._owns_client:
            await self.client.aclose()
