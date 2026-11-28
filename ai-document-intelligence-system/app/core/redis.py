"""Async Redis client helpers, JSON caching, and auto-renewing distributed locking."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, TypeAlias

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError, WatchError

from app.core.logging import sanitize_error_message

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from app.core.config import Settings

    RedisClient: TypeAlias = Redis[str]
else:
    RedisClient = Redis

logger = logging.getLogger(__name__)

_UNLOCK_LUA_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

_EXTEND_LOCK_LUA_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("expire", KEYS[1], tonumber(ARGV[2]))
else
    return 0
end
"""


class DistributedLockError(Exception):
    """Raised when a distributed Redis lock cannot be acquired."""


def create_redis_client(settings: Settings) -> RedisClient:
    """Create an async Redis client with connection pooling and decode_responses."""
    return Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        health_check_interval=30,
    )


async def close_redis_client(redis: RedisClient) -> None:
    """Close async Redis client safely across redis-py versions."""
    aclose_fn = getattr(redis, "aclose", None)
    if callable(aclose_fn):
        await aclose_fn()
    else:
        await redis.close()


async def cache_get_json(redis: RedisClient, key: str) -> Any | None:
    """Fetch and deserialize a JSON cache entry, returning None on miss or error."""
    try:
        raw = await redis.get(key)
        if raw is None:
            return None
        return json.loads(raw)
    except (RedisError, json.JSONDecodeError) as exc:
        logger.warning(
            "Redis cache read failed",
            extra={"key": key, "error": sanitize_error_message(exc)},
        )
        return None


async def cache_set_json(redis: RedisClient, key: str, value: Any, *, ttl_seconds: int) -> None:
    """Serialize and store a JSON payload in Redis with an expiration TTL."""
    try:
        serialized = json.dumps(value, default=str)
        await redis.set(key, serialized, ex=ttl_seconds)
    except (RedisError, TypeError) as exc:
        logger.warning(
            "Redis cache write failed",
            extra={"key": key, "error": sanitize_error_message(exc)},
        )


async def cache_delete(redis: RedisClient, *keys: str) -> None:
    """Delete one or more cache keys safely."""
    if not keys:
        return
    try:
        await redis.delete(*keys)
    except RedisError as exc:
        logger.warning(
            "Redis cache delete failed",
            extra={"keys": keys, "error": sanitize_error_message(exc)},
        )


async def cache_delete_prefix(redis: RedisClient, prefix: str) -> None:
    """Scan and delete keys matching a prefix without blocking Redis."""
    try:
        batch: list[str] = []
        async for key in redis.scan_iter(match=f"{prefix}*", count=100):
            batch.append(str(key))
            if len(batch) >= 100:
                await redis.delete(*batch)
                batch.clear()
        if batch:
            await redis.delete(*batch)
    except RedisError as exc:
        logger.warning(
            "Redis prefix invalidation failed",
            extra={"prefix": prefix, "error": sanitize_error_message(exc)},
        )


async def _cas_delete_with_watch(redis: RedisClient, lock_key: str, owner_token: str) -> None:
    """Atomically delete lock_key via WATCH/MULTI/EXEC only when value matches owner_token."""
    async with redis.pipeline(transaction=True) as pipe:
        try:
            await pipe.watch(lock_key)
            current = await pipe.get(lock_key)
            if current == owner_token:
                pipe.multi()
                pipe.delete(lock_key)
                await pipe.execute()
            else:
                await pipe.unwatch()
        except WatchError:
            return


async def _cas_expire_with_watch(
    redis: RedisClient,
    lock_key: str,
    owner_token: str,
    ttl_seconds: int,
) -> bool:
    """Atomically extend lock TTL via WATCH/MULTI/EXEC only when owned by owner_token."""
    async with redis.pipeline(transaction=True) as pipe:
        try:
            await pipe.watch(lock_key)
            current = await pipe.get(lock_key)
            if current != owner_token:
                await pipe.unwatch()
                return False
            pipe.multi()
            pipe.expire(lock_key, ttl_seconds)
            results = await pipe.execute()
            return bool(results and results[0])
        except WatchError:
            return False


async def renew_distributed_lock(
    redis: RedisClient,
    lock_key: str,
    owner_token: str,
    *,
    ttl_seconds: int,
) -> bool:
    """Extend lock TTL atomically if still held by owner_token."""
    try:
        res = await redis.eval(  # type: ignore[no-untyped-call]
            _EXTEND_LOCK_LUA_SCRIPT,
            1,
            lock_key,
            owner_token,
            str(ttl_seconds),
        )
        return bool(res)
    except ResponseError:
        return await _cas_expire_with_watch(redis, lock_key, owner_token, ttl_seconds)


async def _release_lock_safe(redis: RedisClient, lock_key: str, owner_token: str) -> None:
    """Release lock atomically only if still owned by owner_token (Lua or WATCH/MULTI)."""
    try:
        await redis.eval(_UNLOCK_LUA_SCRIPT, 1, lock_key, owner_token)  # type: ignore[no-untyped-call]
    except ResponseError:
        await _cas_delete_with_watch(redis, lock_key, owner_token)


@asynccontextmanager
async def distributed_lock(
    redis: RedisClient,
    lock_key: str,
    *,
    ttl_seconds: int = 600,
    auto_renew: bool = False,
    renew_interval_seconds: float | None = None,
) -> AsyncIterator[str]:
    """Acquire atomic NX distributed lock, optionally renewing TTL in a heartbeat task."""
    owner_token = uuid.uuid4().hex
    acquired = await redis.set(lock_key, owner_token, nx=True, ex=ttl_seconds)
    if not acquired:
        raise DistributedLockError(f"Lock already held for key '{lock_key}'.")

    heartbeat_task: asyncio.Task[None] | None = None
    if auto_renew and ttl_seconds >= 1:
        interval = (
            renew_interval_seconds
            if renew_interval_seconds is not None
            else max(0.25, ttl_seconds / 3.0)
        )

        async def _heartbeat() -> None:
            while True:
                await asyncio.sleep(interval)
                try:
                    renewed = await renew_distributed_lock(
                        redis,
                        lock_key,
                        owner_token,
                        ttl_seconds=ttl_seconds,
                    )
                    if not renewed:
                        return
                except RedisError as exc:
                    logger.warning(
                        "Failed to renew distributed lock TTL",
                        extra={"lock_key": lock_key, "error": sanitize_error_message(exc)},
                    )

        heartbeat_task = asyncio.create_task(_heartbeat())

    try:
        yield owner_token
    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task
        try:
            await _release_lock_safe(redis, lock_key, owner_token)
        except RedisError as exc:
            logger.error(
                "Failed to release distributed lock",
                extra={"lock_key": lock_key, "error": sanitize_error_message(exc)},
            )
