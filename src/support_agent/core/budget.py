"""Per-user, per-UTC-day token and embedding budgets.

Counters live in Redis with a 48-hour TTL (long enough for a UTC day plus
skew, short enough to self-clean). Every check-and-charge is one Lua script,
so concurrent requests cannot both pass a read and overspend the cap. Reads
are fail-closed: without Redis the agent must not spend an unbudgeted call.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import redis.asyncio as redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

_BUDGET_TTL_SECONDS = 2 * 86_400

# Atomic "reserve": both caps are checked and both counters are charged in a
# single round trip. Lua runs to completion on the server, so a concurrent
# flood cannot observe the same pre-charge value.
_RESERVE_LUA = """
local token_limit = tonumber(ARGV[1])
local embedding_limit = tonumber(ARGV[2])
local tokens = tonumber(ARGV[3])
local embeddings = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])
local token_key = KEYS[1]
local embedding_key = KEYS[2]
local used_tokens = tonumber(redis.call('GET', token_key) or '0')
local used_embeddings = tonumber(redis.call('GET', embedding_key) or '0')
if used_tokens + tokens > token_limit then
  return {0, 'daily_token_budget', tostring(used_tokens), tostring(token_limit)}
end
if used_embeddings + embeddings > embedding_limit then
  return {0, 'daily_embedding_budget', tostring(used_embeddings), tostring(embedding_limit)}
end
if tokens > 0 then
  redis.call('INCRBY', token_key, tokens)
  if redis.call('PTTL', token_key) < 0 then redis.call('EXPIRE', token_key, ttl) end
end
if embeddings > 0 then
  redis.call('INCRBY', embedding_key, embeddings)
  if redis.call('PTTL', embedding_key) < 0 then redis.call('EXPIRE', embedding_key, ttl) end
end
return {1, 'ok', tostring(used_tokens + tokens), tostring(used_embeddings + embeddings)}
"""

# Atomic "settle": replace a conservative reservation with the actual usage.
# INCRBY preserves an existing TTL; the floor at zero prevents a negative
# counter if the reservation exceeded the real cost.
_SETTLE_LUA = """
local key = KEYS[1]
local delta = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
local current = tonumber(redis.call('GET', key) or '0')
local updated = current + delta
if updated < 0 then updated = 0 end
if updated == 0 then
  redis.call('DEL', key)
else
  redis.call('INCRBY', key, updated - current)
  if redis.call('PTTL', key) < 0 then redis.call('EXPIRE', key, ttl) end
end
return tostring(updated)
"""


@dataclass(frozen=True, slots=True)
class BudgetResult:
    tokens_used: int
    embeddings_used: int
    tokens_remaining: int
    embeddings_remaining: int
    reserved_tokens: int = 0
    reserved_embeddings: int = 0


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


async def reserve_budget(
    client: redis.Redis,
    *,
    user_id: str,
    day: Any,
    token_limit: int,
    embedding_limit: int,
    tokens: int = 0,
    embeddings: int = 0,
    now: datetime | None = None,
) -> BudgetResult:
    """Atomically check both caps and reserve the estimated cost.

    The returned reservation must be passed back to :func:`consume_budget` so
    the counters end up recording actual usage, not the estimate.
    """
    try:
        # redis-py types `eval` as sync-or-async; on the asyncio client the
        # awaitable branch is the real one.
        pending = cast(
            Awaitable[Any],
            client.eval(
                _RESERVE_LUA,
                2,
                _key(user_id, day, "tokens"),
                _key(user_id, day, "embeddings"),
                str(token_limit),
                str(embedding_limit),
                str(tokens),
                str(embeddings),
                str(_BUDGET_TTL_SECONDS),
            ),
        )
        raw = cast(list[Any], await pending)
    except (RedisError, OSError) as exc:
        logger.error("budget reservation failed", extra={"error": type(exc).__name__})
        raise BudgetUnavailable("budget store unavailable") from exc
    allowed = int(raw[0]) == 1
    reason = str(raw[1])
    used = int(raw[2])
    retry_after = _seconds_until_utc_midnight(now or datetime.now(tz=UTC))
    if not allowed:
        limit = token_limit if reason == "daily_token_budget" else embedding_limit
        raise BudgetExceeded(reason=reason, used=used, limit=limit, retry_after_seconds=retry_after)
    return BudgetResult(
        tokens_used=int(raw[2]),
        embeddings_used=int(raw[3]),
        tokens_remaining=token_limit - int(raw[2]),
        embeddings_remaining=embedding_limit - int(raw[3]),
        reserved_tokens=tokens,
        reserved_embeddings=embeddings,
    )


async def consume_budget(
    client: redis.Redis,
    *,
    user_id: str,
    day: Any,
    tokens: int = 0,
    embeddings: int = 0,
    reserved_tokens: int = 0,
    reserved_embeddings: int = 0,
    best_effort: bool = False,
) -> None:
    """Settle a reservation to actual usage; charges fully when no reservation
    was made (the legacy direct-call path).

    A write failure normally fails closed. Request routes pass
    ``best_effort=True``: the call already happened, and the reservation is a
    conservative upper bound, so logging the failure is safer than returning a
    500 after the provider was paid.
    """
    try:
        for resource, amount, reserved in (
            ("tokens", tokens, reserved_tokens),
            ("embeddings", embeddings, reserved_embeddings),
        ):
            delta = amount - reserved
            if delta == 0:
                continue
            pending = cast(
                Awaitable[Any],
                client.eval(
                    _SETTLE_LUA,
                    1,
                    _key(user_id, day, resource),
                    str(delta),
                    str(_BUDGET_TTL_SECONDS),
                ),
            )
            await pending
    except (RedisError, OSError) as exc:
        logger.error("budget write failed", extra={"error": type(exc).__name__})
        if not best_effort:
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
    """Read both counters and reject a spend that has already hit either cap.

    This is an observational helper (tests, diagnostics). Request paths use
    :func:`reserve_budget` so the check and the charge cannot race.
    """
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
