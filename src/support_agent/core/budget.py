"""Per-user, per-UTC-day token and embedding budgets.

Counters live in Redis with a 48-hour TTL (long enough for a UTC day plus
skew, short enough to self-clean). Reads are fail-closed: without Redis the
agent must not spend an unbudgeted provider call.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import redis.asyncio as redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

_BUDGET_TTL_SECONDS = 2 * 86_400


@dataclass(frozen=True, slots=True)
class BudgetResult:
    tokens_used: int
    embeddings_used: int
    tokens_remaining: int
    embeddings_remaining: int


class BudgetExceeded(RuntimeError):
    """A daily cap is spent; ``reason`` names the exhausted resource."""

    def __init__(self, *, reason: str, used: int, limit: int, retry_after_seconds: int) -> None:
        super().__init__(reason)
        self.reason = reason
        self.used = used
        self.limit = limit
        self.retry_after_seconds = retry_after_seconds


class BudgetUnavailable(RuntimeError):
    """Redis is down; callers should answer 503 rather than spend unchecked."""


def _key(user_id: str, day: Any, resource: str) -> str:
    return f"budget:v1:{user_id}:{day}:{resource}"


def _seconds_until_utc_midnight(now: datetime) -> int:
    tomorrow = datetime(now.year, now.month, now.day, tzinfo=UTC) + timedelta(days=1)
    return max(1, int((tomorrow - now).total_seconds()))


async def consume_budget(
    client: redis.Redis,
    *,
    user_id: str,
    day: Any,
    tokens: int = 0,
    embeddings: int = 0,
) -> None:
    """Charge actual usage after a provider call. Also fails closed: a missing
    counter must never become a free, unmetered provider call."""
    try:
        for resource, amount in (("tokens", tokens), ("embeddings", embeddings)):
            if amount <= 0:
                continue
            key = _key(user_id, day, resource)
            await client.incrby(key, amount)
            if await client.pttl(key) < 0:
                await client.expire(key, _BUDGET_TTL_SECONDS)
    except (RedisError, OSError) as exc:
        logger.error("budget write failed", extra={"error": type(exc).__name__})
        raise BudgetUnavailable("budget store unavailable") from exc


async def check_budget(
    client: redis.Redis,
    *,
    user_id: str,
    day: Any,
    token_limit: int,
    embedding_limit: int,
    now: datetime | None = None,
) -> BudgetResult:
    """Read both counters and reject a spend that has already hit either cap."""
    try:
        values = cast(
            list[Any],
            await client.mget(_key(user_id, day, "tokens"), _key(user_id, day, "embeddings")),
        )
    except (RedisError, OSError) as exc:
        logger.error("budget read failed", extra={"error": type(exc).__name__})
        raise BudgetUnavailable("budget store unavailable") from exc
    tokens = int(values[0] or 0) if len(values) > 0 else 0
    embeddings = int(values[1] or 0) if len(values) > 1 else 0
    retry_after = _seconds_until_utc_midnight(now or datetime.now(tz=UTC))
    if tokens >= token_limit:
        raise BudgetExceeded(
            reason="daily_token_budget",
            used=tokens,
            limit=token_limit,
            retry_after_seconds=retry_after,
        )
    if embeddings >= embedding_limit:
        raise BudgetExceeded(
            reason="daily_embedding_budget",
            used=embeddings,
            limit=embedding_limit,
            retry_after_seconds=retry_after,
        )
    return BudgetResult(
        tokens_used=tokens,
        embeddings_used=embeddings,
        tokens_remaining=token_limit - tokens,
        embeddings_remaining=embedding_limit - embeddings,
    )
