"""Pre-auth IP/path limiting and short-lived negative kid cache."""

from __future__ import annotations

from typing import Annotated, Any

import fakeredis.aioredis
import httpx
import jwt
import pytest
from fastapi import Depends, FastAPI

from support_agent.api import middleware as middleware_module
from support_agent.core import auth as auth_module
from support_agent.core.auth import IdentityProviderUnavailable, OIDCVerifier, TokenError
from support_agent.core.config import Settings
from support_agent.core.ratelimit import normalise_path


@pytest.fixture
def fake_redis() -> fakeredis.aioredis.FakeRedis:
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


def test_path_buckets_are_bounded() -> None:
    assert normalise_path("/documents/1b4e28ba-2fa1-11d2-883f-b9a761bde3fb") == "/documents"
    assert (
        normalise_path("/documents/1b4e28ba-2fa1-11d2-883f-b9a761bde3fb/review")
        == "/documents/review"
    )
    assert normalise_path("/chat?x=1") == "/chat"
    assert normalise_path("/totally/unknown/deep/path") == "/other"


async def _limited_app(
    monkeypatch: pytest.MonkeyPatch,
    fake_redis: fakeredis.aioredis.FakeRedis,
    *,
    limit: int = 2,
) -> httpx.AsyncClient:
    settings = Settings(_env_file=None, pre_auth_requests=limit, pre_auth_window_seconds=60)
    monkeypatch.setattr(middleware_module, "get_settings", lambda: settings)
    monkeypatch.setattr(middleware_module, "get_redis", lambda: fake_redis)
    app = FastAPI()
    app.add_middleware(
        middleware_module.PreAuthRateLimitMiddleware,
        settings=settings,
    )

    @app.get("/chat")
    async def endpoint(_user: Annotated[str, Depends(_fake_user)]) -> dict[str, str]:
        return {"ok": "true"}

    @app.get("/other")
    async def other_endpoint() -> dict[str, str]:
        return {"ok": "true"}

    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def _fake_user() -> str:
    return "alice"


@pytest.mark.asyncio
async def test_preauth_limit_blocks_by_ip_and_path(
    monkeypatch: pytest.MonkeyPatch, fake_redis: fakeredis.aioredis.FakeRedis
) -> None:
    client = await _limited_app(monkeypatch, fake_redis)
    async with client:
        assert (await client.get("/chat")).status_code == 200
        assert (await client.get("/chat")).status_code == 200
        blocked = await client.get("/chat")
        assert blocked.status_code == 429
        assert blocked.json()["detail"]["error"] == "pre_auth_rate_limited"
        assert blocked.headers["retry-after"]
        # Another path from the same IP has an independent bucket.
        assert (await client.get("/other")).status_code == 200


@pytest.mark.asyncio
async def test_preauth_fail_closed_when_redis_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=None, pre_auth_requests=2, pre_auth_window_seconds=60)
    monkeypatch.setattr(middleware_module, "get_settings", lambda: settings)

    class Broken:
        async def eval(self, *args: object, **kwargs: object) -> Any:
            raise OSError("connection refused")

    monkeypatch.setattr(middleware_module, "get_redis", lambda: Broken())
    app = FastAPI()

    @app.get("/chat")
    async def endpoint() -> dict[str, str]:
        return {"ok": "true"}

    app.add_middleware(middleware_module.PreAuthRateLimitMiddleware, settings=settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/chat")
    assert response.status_code == 503


@pytest.mark.asyncio
async def test_unknown_kid_is_cached_and_not_refetched(
    monkeypatch: pytest.MonkeyPatch, fake_redis: fakeredis.aioredis.FakeRedis
) -> None:
    monkeypatch.setattr(auth_module.jwt, "get_unverified_header", lambda _: {"kid": "bad-kid"})

    class StubClient:
        calls = 0

        def get_signing_key_from_jwt(self, token: str) -> Any:
            type(self).calls += 1
            raise jwt.PyJWKClientError("Unable to find a matching kid for token")

    verifier = OIDCVerifier(
        issuer="https://issuer.example",
        audience="support-agent-api",
        jwks_uri="https://issuer.example/keys",
        jwks_client=StubClient(),  # type: ignore[arg-type]
        negative_cache=fake_redis,
        negative_cache_ttl_seconds=60,
    )
    with pytest.raises(IdentityProviderUnavailable):
        await verifier.verify("dummy")
    with pytest.raises(TokenError):
        await verifier.verify("dummy")
    assert StubClient.calls == 1
    import hashlib

    digest = hashlib.sha256(b"https://issuer.example:bad-kid").hexdigest()[:32]
    ttl = await fake_redis.ttl(f"oidc:unknown-kid:{digest}")
    assert 0 < ttl <= 60
