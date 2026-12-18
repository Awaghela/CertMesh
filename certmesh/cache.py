"""Redis helpers. Every call fails open: if Redis is down the platform gets slower, not broken."""

import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import redis.asyncio as redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

log = logging.getLogger("certmesh.cache")
ERRORS = (RedisError, OSError, TimeoutError)
WAKE_KEY = "certmesh:wake"
WORKER_PREFIX = "certmesh:worker:"


class Cache:
    def __init__(self, url: str):
        self.redis = redis.from_url(
            url,
            decode_responses=True,
            socket_timeout=3,
            socket_connect_timeout=1,
            retry=Retry(NoBackoff(), 1),
        )
        self._down_until = 0.0

    async def _try(self, call: Callable[[], Awaitable[Any]], default: Any = None) -> Any:
        if time.monotonic() < self._down_until:
            return default
        try:
            return await call()
        except ERRORS as exc:
            # Skip Redis briefly so an outage does not add a timeout to every request.
            self._down_until = time.monotonic() + 2
            log.warning("redis unavailable, continuing without cache: %s", exc)
            return default

    async def get_or_load(self, key: str, ttl: int, load: Callable[[], Awaitable[Any]]) -> Any:
        """Read-through cache for JSON values. `None` is never cached."""
        key = f"certmesh:cache:{key}"
        hit = await self._try(lambda: self.redis.get(key))
        if hit is not None:
            await self._try(lambda: self.redis.incr("certmesh:stats:hits"))
            return json.loads(hit)
        value = await load()
        if value is not None:
            async def store():
                async with self.redis.pipeline(transaction=False) as pipe:
                    pipe.set(key, json.dumps(value, default=str), ex=ttl)
                    pipe.incr("certmesh:stats:misses")
                    await pipe.execute()

            await self._try(store)
        return value

    async def drop(self, *keys: str) -> None:
        if keys:
            await self._try(lambda: self.redis.delete(*(f"certmesh:cache:{k}" for k in keys)))

    async def stats(self) -> dict:
        async def read():
            hits, misses = await self.redis.mget("certmesh:stats:hits", "certmesh:stats:misses")
            return {"up": True, "hits": int(hits or 0), "misses": int(misses or 0)}

        return await self._try(read, {"up": False, "hits": 0, "misses": 0})

    # Worker coordination -------------------------------------------------------

    async def wake(self, count: int = 1) -> None:
        """Nudge idle workers. The list is capped: a lost nudge only costs one poll interval."""
        async def push():
            async with self.redis.pipeline(transaction=False) as pipe:
                pipe.lpush(WAKE_KEY, *["1"] * min(max(count, 1), 32))
                pipe.ltrim(WAKE_KEY, 0, 63)
                await pipe.execute()

        await self._try(push)

    async def wait_for_wake(self, seconds: float) -> bool:
        """True if nudged or the wait ran its course; False if Redis could not be used."""
        async def pop():
            await self.redis.blpop([WAKE_KEY], timeout=seconds)
            return True

        return await self._try(pop, False)

    async def heartbeat(self, worker_id: str, data: dict) -> None:
        await self._try(
            lambda: self.redis.set(WORKER_PREFIX + worker_id, json.dumps(data), ex=15)
        )

    async def forget_worker(self, worker_id: str) -> None:
        await self._try(lambda: self.redis.delete(WORKER_PREFIX + worker_id))

    async def workers(self) -> list[dict]:
        async def read():
            keys = [k async for k in self.redis.scan_iter(WORKER_PREFIX + "*", count=200)]
            values = await self.redis.mget(keys) if keys else []
            return sorted((json.loads(v) for v in values if v), key=lambda w: w["id"])

        return await self._try(read, [])

    async def close(self) -> None:
        await self.redis.aclose()
