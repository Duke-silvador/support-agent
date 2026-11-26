"""Per-user daily token and embedding budgets backed by Redis."""

from __future__ import annotations

import asyncio
from datetime import date

import fakeredis.aioredis
import pytest

from support_agent.core.budget import (
    BudgetExceeded,
    check_budget,
    consume_budget,
    reserve_budget,
)

_DAY = date(2026, 11, 26)


@pytest.fixture
def fake_redis() -> fakeredis.aioredis.FakeRedis:
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.mark.asyncio
async def test_budget_accumulates_per_user_and_day(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    await consume_budget(fake_redis, user_id="alice", day=_DAY, tokens=1500, embeddings=3)
    await consume_budget(fake_redis, user_id="alice", day=_DAY, tokens=500, embeddings=1)
    result = await check_budget(
        fake_redis, user_id="alice", day=_DAY, token_limit=3000, embedding_limit=10
    )
    assert (result.tokens_used, result.embeddings_used) == (2000, 4)
    assert result.tokens_remaining == 1000
    bob = await check_budget(
        fake_redis, user_id="bob", day=_DAY, token_limit=3000, embedding_limit=10
    )
    assert (bob.tokens_used, bob.embeddings_used) == (0, 0)


@pytest.mark.asyncio
async def test_token_budget_exceeded_has_a_reason(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    await consume_budget(fake_redis, user_id="alice", day=_DAY, tokens=3001, embeddings=0)
    with pytest.raises(BudgetExceeded) as exc:
        await check_budget(
            fake_redis, user_id="alice", day=_DAY, token_limit=3000, embedding_limit=10
        )
    assert exc.value.reason == "daily_token_budget"
    assert exc.value.retry_after_seconds > 0


@pytest.mark.asyncio
async def test_embedding_budget_exceeded_has_a_reason(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    await consume_budget(fake_redis, user_id="alice", day=_DAY, tokens=0, embeddings=11)
    with pytest.raises(BudgetExceeded) as exc:
        await check_budget(
            fake_redis, user_id="alice", day=_DAY, token_limit=3000, embedding_limit=10
        )
    assert exc.value.reason == "daily_embedding_budget"


@pytest.mark.asyncio
async def test_budget_keys_expire_after_the_day(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    await consume_budget(fake_redis, user_id="alice", day=_DAY, tokens=10, embeddings=1)
    keys = await fake_redis.keys(f"budget:v1:alice:{_DAY.isoformat()}:*")
    assert len(keys) == 2
    ttls = [await fake_redis.ttl(key) for key in keys]
    assert all(0 < ttl <= 172_800 for ttl in ttls)


@pytest.mark.asyncio
async def test_budget_fails_closed_when_redis_is_down() -> None:
    class Broken:
        async def mget(self, *args: object) -> None:
            raise OSError("connection refused")

    with pytest.raises(RuntimeError):
        await check_budget(
            Broken(),  # type: ignore[arg-type]
            user_id="alice",
            day=_DAY,
            token_limit=3000,
            embedding_limit=10,
        )


@pytest.mark.asyncio
async def test_concurrent_reserves_cannot_overspend_the_cap(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    async def attempt() -> bool:
        try:
            await reserve_budget(
                fake_redis,
                user_id="race",
                day=_DAY,
                token_limit=10,
                embedding_limit=10,
                tokens=4,
            )
        except BudgetExceeded:
            return False
        return True

    results = await asyncio.gather(*(attempt() for _ in range(5)))
    assert results.count(True) == 2
    assert await fake_redis.get(f"budget:v1:race:{_DAY.isoformat()}:tokens") == "8"


@pytest.mark.asyncio
async def test_rejected_reserve_does_not_charge_the_counter(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    await consume_budget(fake_redis, user_id="alice", day=_DAY, tokens=9)
    with pytest.raises(BudgetExceeded):
        await reserve_budget(
            fake_redis,
            user_id="alice",
            day=_DAY,
            token_limit=10,
            embedding_limit=10,
            tokens=2,
        )
    assert await fake_redis.get(f"budget:v1:alice:{_DAY.isoformat()}:tokens") == "9"


@pytest.mark.asyncio
async def test_settle_replaces_the_reservation_with_actual_usage(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    reservation = await reserve_budget(
        fake_redis,
        user_id="alice",
        day=_DAY,
        token_limit=3000,
        embedding_limit=10,
        tokens=800,
        embeddings=1,
    )
    await consume_budget(
        fake_redis,
        user_id="alice",
        day=_DAY,
        tokens=200,
        embeddings=1,
        reserved_tokens=reservation.reserved_tokens,
        reserved_embeddings=reservation.reserved_embeddings,
    )
    result = await check_budget(
        fake_redis, user_id="alice", day=_DAY, token_limit=3000, embedding_limit=10
    )
    assert (result.tokens_used, result.embeddings_used) == (200, 1)


@pytest.mark.asyncio
async def test_settle_never_leaves_a_negative_counter(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    await consume_budget(fake_redis, user_id="alice", day=_DAY, embeddings=1)
    await consume_budget(fake_redis, user_id="alice", day=_DAY, embeddings=0, reserved_embeddings=1)
    assert await fake_redis.get(f"budget:v1:alice:{_DAY.isoformat()}:embeddings") is None


@pytest.mark.asyncio
async def test_reserve_sets_a_ttl(fake_redis: fakeredis.aioredis.FakeRedis) -> None:
    await reserve_budget(
        fake_redis, user_id="alice", day=_DAY, token_limit=3000, embedding_limit=10, tokens=1
    )
    ttl = await fake_redis.ttl(f"budget:v1:alice:{_DAY.isoformat()}:tokens")
    assert 0 < ttl <= 172_800
