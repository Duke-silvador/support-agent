"""Shutdown must tolerate connections bound to an already-closed loop."""

from __future__ import annotations

import pytest

from support_agent.core import redis as redis_module


class _ClosedLoopClient:
    async def aclose(self) -> None:
        raise RuntimeError("Event loop is closed")


@pytest.mark.asyncio
async def test_close_redis_ignores_a_closed_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    closed = _ClosedLoopClient()
    monkeypatch.setattr(redis_module, "_client", closed)

    await redis_module.close_redis()

    assert redis_module.get_redis() is not closed
