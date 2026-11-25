"""Public health contract: static liveness, opaque readiness, operator details."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException, Response

from support_agent.api import app as app_module
from support_agent.api import schemas
from support_agent.api.routes import health
from support_agent.core.config import Settings, get_settings
from support_agent.core.identity import Identity


def _ping(ok: bool) -> Callable[[], Awaitable[bool]]:
    async def ping() -> bool:
        return ok

    return ping


def test_public_schemas_have_no_details() -> None:
    assert set(schemas.LivenessResponse.model_fields) == {"status"}
    assert set(schemas.ReadinessResponse.model_fields) == {"status"}


async def test_live_never_touches_dependencies() -> None:
    with (
        patch.object(health, "ping_database", side_effect=AssertionError("DB touched")),
        patch.object(health, "ping_redis", side_effect=AssertionError("Redis touched")),
    ):
        body = await health.live()
    assert body.model_dump() == {"status": "ok"}


async def test_ready_ok_has_opaque_public_body() -> None:
    with (
        patch.object(health, "ping_database", new=_ping(True)),
        patch.object(health, "ping_redis", new=_ping(True)),
    ):
        response = Response()
        body = await health.ready(response)
    assert response.status_code == 200
    assert body.model_dump() == {"status": "ok"}


async def test_ready_failure_is_503_without_details() -> None:
    with (
        patch.object(health, "ping_database", new=_ping(True)),
        patch.object(health, "ping_redis", new=_ping(False)),
    ):
        response = Response()
        body = await health.ready(response)
    assert response.status_code == 503
    assert body.model_dump() == {"status": "unavailable"}


async def test_details_denies_non_operator() -> None:
    with pytest.raises(HTTPException) as exc:
        await health.details(
            identity=Identity("test-user"),
            settings=get_settings(),
        )
    assert exc.value.status_code == 403


async def test_details_for_operator_contains_full_state() -> None:
    with (
        patch.object(health, "ping_database", new=_ping(True)),
        patch.object(health, "ping_redis", new=_ping(True)),
    ):
        body = await health.details(
            identity=Identity("operator-1"),
            settings=get_settings(),
        )
    payload = body.model_dump()
    assert payload["environment"] == get_settings().environment
    assert set(payload["providers"]) >= {"llm", "llm_model", "embedding", "embedding_model"}
    assert payload["checks"] == {"database": "ok", "redis": "ok"}


async def test_prod_app_hides_legacy_health_and_docs() -> None:
    prod = Settings(
        _env_file=None,
        environment="prod",
        auth_mode="oidc",
        oidc_issuer="https://issuer.example",
        oidc_audience="support-agent-api",
        operator_ids="operator-1",
        otel_enabled=False,
    )
    with patch.object(app_module, "get_settings", return_value=prod):
        created = app_module.create_app()
    transport = httpx.ASGITransport(app=created)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        live = await client.get("/health/live")
        legacy = await client.get("/health")
        docs = await client.get("/openapi.json")
    assert live.status_code == 200
    assert live.json() == {"status": "ok"}
    assert legacy.status_code == 404
    assert docs.status_code == 404


async def test_legacy_health_is_not_a_public_details_endpoint() -> None:
    """The legacy route is registered outside prod only; it keeps the old contract."""
    with (
        patch.object(health, "ping_database", new=_ping(True)),
        patch.object(health, "ping_redis", new=_ping(True)),
    ):
        body = await health.legacy_health()
    assert body.model_dump()["checks"] == {"database": "ok", "redis": "ok"}
