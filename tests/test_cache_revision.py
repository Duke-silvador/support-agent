"""The corpus revision must advance on review, not just on upload."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from support_agent.core.cache import corpus_version

_BASE = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)


class _Session:
    def __init__(self, modified: datetime) -> None:
        self.modified = modified

    async def execute(self, statement: Any) -> Any:
        return SimpleNamespace(one=lambda: (3, _BASE, self.modified))


@pytest.mark.asyncio
async def test_revision_changes_when_a_review_bumps_updated_at() -> None:
    before = await corpus_version(_Session(_BASE))  # type: ignore[arg-type]
    after = await corpus_version(_Session(_BASE + timedelta(microseconds=1)))  # type: ignore[arg-type]
    assert before != after
