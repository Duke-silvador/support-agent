"""Shared FastAPI dependencies."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Response, status

from support_agent.core.budget import (
    BudgetExceeded,
    BudgetResult,
    BudgetUnavailable,
    reserve_budget,
)
from support_agent.core.config import Settings, get_settings
from support_agent.core.identity import get_user_id
from support_agent.core.ratelimit import RateLimitResult, RateLimitUnavailable, check_rate_limit
from support_agent.core.redis import get_redis

_USER = Annotated[str, Depends(get_user_id)]
_SETTINGS_DEP = Annotated[Settings, Depends(get_settings)]


def is_operator(user_id: str, settings: Settings, roles: frozenset[str] = frozenset()) -> bool:
    """Operators are an allowlist of subjects plus an optional IdP role.

    An empty configuration denies by default. ``ALLOW_ANON_OPERATORS=true``
    exists only for local demos/tests; prod rejects it at config validation time.
    """
    if settings.oidc_operator_role and settings.oidc_operator_role in roles:
        return True
    operators = settings.operators
    if not operators:
        return settings.allow_anon_operators
    return user_id in operators


async def enforce_rate_limit(
    response: Response,
    user_id: _USER,
    settings: _SETTINGS_DEP,
) -> RateLimitResult:
    """20 requests / user / minute by default. Fails closed if Redis is down."""
    try:
        result = await check_rate_limit(
            get_redis(),
            user_id=user_id,
            limit=settings.rate_limit_requests,
            window_seconds=settings.rate_limit_window_seconds,
        )
    except RateLimitUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="request limiter unavailable; retry shortly",
        ) from exc

    response.headers["X-RateLimit-Limit"] = str(result.limit)
    response.headers["X-RateLimit-Remaining"] = str(result.remaining)
    response.headers["X-RateLimit-Reset"] = str(result.reset_seconds)

    if not result.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "error": "rate_limited",
                "limit": result.limit,
                "window_seconds": settings.rate_limit_window_seconds,
                "retry_after_seconds": result.reset_seconds,
            },
            headers={
                "Retry-After": str(result.reset_seconds),
                "X-RateLimit-Limit": str(result.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(result.reset_seconds),
            },
        )
    return result


async def _enforce_budget(
    user_id: str,
    settings: Settings,
    *,
    tokens: int,
    embeddings: int,
) -> BudgetResult:
    """Reserve an estimate atomically; the route settles it to actual usage."""
    try:
        return await reserve_budget(
            get_redis(),
            user_id=user_id,
            day=datetime.now(tz=UTC).date().isoformat(),
            token_limit=settings.daily_token_budget,
            embedding_limit=settings.daily_embedding_budget,
            tokens=tokens,
            embeddings=embeddings,
        )
    except BudgetExceeded as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "error": "daily_budget_exceeded",
                "reason": exc.reason,
                "used": exc.used,
                "limit": exc.limit,
                "retry_after_seconds": exc.retry_after_seconds,
            },
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except BudgetUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="daily budget store unavailable; retry shortly",
        ) from exc


async def enforce_daily_budget(
    user_id: _USER,
    settings: _SETTINGS_DEP,
) -> BudgetResult:
    """Chat: reserve the output cap plus one query vector before the call."""
    return await _enforce_budget(user_id, settings, tokens=settings.max_output_tokens, embeddings=1)


async def enforce_upload_daily_budget(
    user_id: _USER,
    settings: _SETTINGS_DEP,
) -> BudgetResult:
    """Upload: reserve a bounded chunk estimate, settle to the real count.

    Reserving the full 500-chunk cap would reject legitimate small documents
    after only 20 uploads; 100 keeps the daily budget useful while still
    bounding a concurrent upload flood to a small multiple of the cap.
    """
    return await _enforce_budget(
        user_id, settings, tokens=0, embeddings=min(100, settings.max_chunks_per_document)
    )
