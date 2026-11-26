"""Per-user daily token and embedding budgets backed by Redis."""

from __future__ import annotations

from datetime import date

import fakeredis.aioredis
import pytest

from support_agent.core.budget import BudgetExceeded, check_budget, consume_budget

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
