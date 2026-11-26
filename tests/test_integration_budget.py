"""Integration: budget exhaustion returns 429 with an explicit reason."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import cast

import httpx
import pytest

from support_agent.api.app import app
from support_agent.core.config import get_settings
from support_agent.core.redis import close_redis, get_redis
from support_agent.db.session import dispose_engine

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def _reset_io() -> AsyncIterator[None]:
    await dispose_engine()
    await close_redis()
    yield
    await dispose_engine()
    await close_redis()


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


async def test_token_budget_exhaustion_is_a_429_with_a_reason(
    client: httpx.AsyncClient,
) -> None:
    user = "budget-user"
    settings = get_settings()
    day = datetime.now(tz=UTC).date().isoformat()
    await get_redis().set(f"budget:v1:{user}:{day}:tokens", settings.daily_token_budget, ex=86_400)

    response = await client.post(
        "/chat",
        json={"question": "How do refunds work?"},
        headers={"X-User-ID": user},
    )
    assert response.status_code == 429, response.text
    detail = cast(dict[str, object], response.json()["detail"])
    assert detail["error"] == "daily_budget_exceeded"
    assert detail["reason"] == "daily_token_budget"
    assert response.headers["retry-after"]


async def test_embedding_budget_exhaustion_is_a_429_with_a_reason(
    client: httpx.AsyncClient,
) -> None:
    user = "budget-embed-user"
    settings = get_settings()
    day = datetime.now(tz=UTC).date().isoformat()
    await get_redis().set(
        f"budget:v1:{user}:{day}:embeddings", settings.daily_embedding_budget, ex=86_400
    )

    response = await client.post(
        "/chat",
        json={"question": "What is the refund window?"},
        headers={"X-User-ID": user},
    )
    assert response.status_code == 429, response.text
    detail = cast(dict[str, object], response.json()["detail"])
    assert detail["reason"] == "daily_embedding_budget"
