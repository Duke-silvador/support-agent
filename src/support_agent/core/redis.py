"""Redis client: rate limiting + response cache live on top of this."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

import redis.asyncio as redis

from support_agent.core.config import get_settings

_client: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(
            get_settings().redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
            health_check_interval=30,
        )
    return _client


async def ping_redis(budget_seconds: float = 2.0) -> bool:
    try:
        async with asyncio.timeout(budget_seconds):
            pong: Any = await get_redis().ping()
        return bool(pong)
    except Exception:
        return False


async def close_redis() -> None:
    """Drop the cached client, tolerating sockets owned by a dead loop.

    pytest-asyncio gives each test a fresh loop; a pooled connection from the
    previous one cannot be closed gracefully (``call_soon`` on a closed loop).
    The reference is discarded either way so the next test gets a fresh client.
    """
    global _client
    client, _client = _client, None
    if client is not None:
        # A closed loop or a vanished socket is safe to ignore at shutdown.
        with suppress(RuntimeError, OSError):
            await client.aclose()
