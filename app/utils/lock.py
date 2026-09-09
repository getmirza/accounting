"""General-purpose async locks with Redis when available, else asyncio.Lock."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterable
from contextlib import AsyncExitStack, asynccontextmanager

DEFAULT_LOCK_TIMEOUT_SECONDS = 60.0
DEFAULT_LOCK_BLOCKING_TIMEOUT_SECONDS = 30.0

logger = logging.getLogger(__name__)

# Process-local locks used when Redis is not configured.
_local_locks: dict[str, asyncio.Lock] = {}
_local_registry_guard = asyncio.Lock()


def _normalize_keys(keys: Iterable[str]) -> list[str]:
    return sorted({str(key) for key in keys if key})


def _get_redis_client(redis: object | None = None) -> object | None:
    """Return an async Redis client, or None when Redis is unavailable."""
    if redis is not None:
        return redis
    try:
        from fastapi_mongo_base.db import get_redis_async_client
    except ImportError:
        return None

    try:
        return get_redis_async_client()
    except Exception:
        logger.debug("Redis unavailable; falling back to asyncio.Lock", exc_info=True)
        return None


async def _local_lock_for(key: str) -> asyncio.Lock:
    async with _local_registry_guard:
        lock = _local_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _local_locks[key] = lock
        return lock


@asynccontextmanager
async def lock_keys(
    keys: Iterable[str],
    *,
    redis: object | None = None,
    lock_timeout: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
    blocking_timeout: float = DEFAULT_LOCK_BLOCKING_TIMEOUT_SECONDS,
    key_prefix: str = "",
) -> AsyncIterator[None]:
    """
    Acquire locks for the given keys in sorted order (deadlock-safe).

    Uses Redis distributed locks when a Redis client is available; otherwise
    falls back to process-local ``asyncio.Lock`` instances keyed by name.
    """
    unique = _normalize_keys(
        f"{key_prefix}{key}" if key_prefix else key for key in keys
    )
    if not unique:
        yield
        return

    client = _get_redis_client(redis)
    async with AsyncExitStack() as stack:
        if client is not None:
            for key in unique:
                lock = client.lock(  # type: ignore[union-attr]
                    key,
                    timeout=lock_timeout,
                    blocking_timeout=blocking_timeout,
                    thread_local=False,
                )
                await stack.enter_async_context(lock)
        else:
            for key in unique:
                await stack.enter_async_context(await _local_lock_for(key))
        yield
