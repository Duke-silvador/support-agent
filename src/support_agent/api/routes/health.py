"""Health endpoints with a deliberately narrow public contract.

``/health/live`` is static (no dependency I/O). ``/health/ready`` reports only
``ok``/``unavailable`` so a load balancer learns nothing about providers or the
environment. ``/health/details`` carries the old diagnostic body but is gated
to operators. The legacy ``/health`` is registered outside prod only, for
backwards compatibility with existing local tooling; prod never exposes it.
"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status

from support_agent import __version__
from support_agent.api.deps import enforce_rate_limit, is_operator
from support_agent.api.schemas import HealthResponse, LivenessResponse, ReadinessResponse
from support_agent.core.config import Settings, get_settings
from support_agent.core.identity import Identity, get_identity
from support_agent.core.redis import ping_redis
from support_agent.db.session import ping_database

router = APIRouter(tags=["ops"])
legacy_router = APIRouter(tags=["ops"])


@router.get("/health/live", response_model=LivenessResponse)
async def live() -> LivenessResponse:
    return LivenessResponse(status="ok")


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "A dependency is unavailable"}},
)
async def ready(response: Response) -> ReadinessResponse:
    db_ok, redis_ok = await asyncio.gather(ping_database(), ping_redis())
    healthy = db_ok and redis_ok
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="ok" if healthy else "unavailable")


@router.get(
    "/health/details",
    response_model=HealthResponse,
    responses={403: {"description": "Operator identity required"}},
    dependencies=[Depends(enforce_rate_limit)],
)
async def details(
    identity: Annotated[Identity, Depends(get_identity)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> HealthResponse:
    if not is_operator(identity.user_id, settings, identity.roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="operator identity required for health details",
        )
    return await _diagnostics(settings)


@legacy_router.get("/health", response_model=HealthResponse, include_in_schema=False)
async def legacy_health() -> HealthResponse:
    """Non-prod compatibility route. Kept out of prod and out of OpenAPI."""
    return await _diagnostics(get_settings())


async def _diagnostics(settings: Settings) -> HealthResponse:
    db_ok, redis_ok = await asyncio.gather(ping_database(), ping_redis())
    checks = {
        "database": "ok" if db_ok else "unavailable",
        "redis": "ok" if redis_ok else "unavailable",
    }
    healthy = all(value == "ok" for value in checks.values())
    return HealthResponse(
        status="ok" if healthy else "degraded",
        service=settings.app_name,
        version=__version__,
        environment=settings.environment,
        checks=checks,
        providers={
            "llm": settings.llm_provider,
            "llm_model": settings.llm_model,
            "embedding": settings.embedding_provider,
            "embedding_model": settings.embedding_model,
        },
    )
