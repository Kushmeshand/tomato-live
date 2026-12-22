from __future__ import annotations

import asyncio
from typing import Any

from app.services.location_service import haversine_km


class _FakePubSub:
    def __init__(self, redis: FakeRedis) -> None:
        self._redis = redis
        self._channels: set[str] = set()
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def subscribe(self, *channels: str) -> None:
        for ch in channels:
            self._channels.add(ch)
            self._redis._subscribers.setdefault(ch, set()).add(self._queue)

    async def unsubscribe(self, *channels: str) -> None:
        targets = channels or tuple(self._channels)
        for ch in targets:
            self._channels.discard(ch)
            subs = self._redis._subscribers.get(ch)
            if subs:
                subs.discard(self._queue)

    async def get_message(
        self,
        ignore_subscribe_messages: bool = True,
        timeout: float = 0.0,
    ) -> dict[str, Any] | None:
        try:
            if timeout and timeout > 0:
                return await asyncio.wait_for(self._queue.get(), timeout=timeout)
            return self._queue.get_nowait()
        except (TimeoutError, asyncio.QueueEmpty):
            return None

    async def aclose(self) -> None:
        await self.unsubscribe()


class _FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self._redis = redis
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def geoadd(self, key: str, values: tuple[float, float, str]) -> _FakePipeline:
        self._ops.append(("geoadd", (key, values), {}))
        return self

    def zadd(self, key: str, mapping: dict[str, float]) -> _FakePipeline:
        self._ops.append(("zadd", (key, mapping), {}))
        return self

    def zrem(self, key: str, *members: str) -> _FakePipeline:
        self._ops.append(("zrem", (key, *members), {}))
        return self

    def rpush(self, key: str, *values: str) -> _FakePipeline:
        self._ops.append(("rpush", (key, *values), {}))
        return self

    def ltrim(self, key: str, start: int, end: int) -> _FakePipeline:
        self._ops.append(("ltrim", (key, start, end), {}))
        return self

    def expire(self, key: str, seconds: int) -> _FakePipeline:
        self._ops.append(("expire", (key, seconds), {}))
        return self

    def publish(self, channel: str, message: str) -> _FakePipeline:
        self._ops.append(("publish", (channel, message), {}))
        return self

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for method_name, args, kwargs in self._ops:
            method = getattr(self._redis, method_name)
            results.append(await method(*args, **kwargs))
        self._ops.clear()
        return results


class FakeRedis:
    """In-memory async Redis subset supporting GEO, ZSET, List, and Pub/Sub for tests."""

    def __init__(self) -> None:
        self.geo: dict[str, dict[str, tuple[float, float]]] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.lists: dict[str, list[str]] = {}
        self.counters: dict[str, int] = {}
        self.ttls: dict[str, int] = {}
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}

    def pipeline(self, transaction: bool = False) -> _FakePipeline:
        return _FakePipeline(self)

    def pubsub(self) -> _FakePubSub:
        return _FakePubSub(self)

    async def geoadd(self, key: str, values: tuple[float, float, str]) -> int:
        lng, lat, member = values
        bucket = self.geo.setdefault(key, {})
        existed = member in bucket
        bucket[str(member)] = (float(lng), float(lat))
        return 0 if existed else 1

    async def geopos(self, key: str, *members: str) -> list[tuple[float, float] | None]:
        bucket = self.geo.get(key, {})
        return [bucket.get(str(m)) for m in members]

    async def geosearch(
        self,
        key: str,
        *,
        longitude: float,
        latitude: float,
        radius: float,
        unit: str = "km",
        sort: str = "ASC",
        withdist: bool = False,
    ) -> list[Any]:
        bucket = self.geo.get(key, {})
        scale = 1000.0 if unit == "m" else 1.0
        matches: list[tuple[str, float]] = []
        for member, (lng, lat) in bucket.items():
            dist_km = haversine_km(latitude, longitude, lat, lng)
            dist = dist_km * scale
            if dist <= radius:
                matches.append((member, dist))
        matches.sort(key=lambda item: item[1], reverse=(sort.upper() == "DESC"))
        if withdist:
            return [(m, d) for m, d in matches]
        return [m for m, _d in matches]

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        bucket = self.zsets.setdefault(key, {})
        added = 0
        for member, score in mapping.items():
            if str(member) not in bucket:
                added += 1
            bucket[str(member)] = float(score)
        return added

    async def zscore(self, key: str, member: str) -> float | None:
        return self.zsets.get(key, {}).get(str(member))

    async def zrangebyscore(self, key: str, min_score: float | str, max_score: float | str) -> list[str]:
        low = float("-inf") if min_score == "-inf" else float(min_score)
        high = float("inf") if max_score == "+inf" else float(max_score)
        bucket = self.zsets.get(key, {})
        items = [(m, s) for m, s in bucket.items() if low <= s <= high]
        items.sort(key=lambda item: item[1])
        return [m for m, _s in items]

    async def zrem(self, key: str, *members: str) -> int:
        removed = 0
        if key in self.zsets:
            for m in members:
                if str(m) in self.zsets[key]:
                    del self.zsets[key][str(m)]
                    removed += 1
        if key in self.geo:
            for m in members:
                if str(m) in self.geo[key]:
                    del self.geo[key][str(m)]
                    removed += 1
        return removed

    async def rpush(self, key: str, *values: str) -> int:
        lst = self.lists.setdefault(key, [])
        lst.extend(str(v) for v in values)
        return len(lst)

    async def ltrim(self, key: str, start: int, end: int) -> bool:
        lst = self.lists.get(key)
        if lst is None:
            return True
        if end == -1:
            self.lists[key] = lst[start:]
        else:
            self.lists[key] = lst[start : end + 1]
        return True

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        lst = self.lists.get(key, [])
        if end == -1:
            return list(lst[start:])
        return list(lst[start : end + 1])

    async def expire(self, key: str, seconds: int) -> bool:
        self.ttls[key] = seconds
        return True

    async def incr(self, key: str) -> int:
        val = self.counters.get(key, 0) + 1
        self.counters[key] = val
        return val

    async def publish(self, channel: str, message: str) -> int:
        subs = list(self._subscribers.get(channel, set()))
        for q in subs:
            await q.put({"type": "message", "channel": channel, "data": message})
        return len(subs)
