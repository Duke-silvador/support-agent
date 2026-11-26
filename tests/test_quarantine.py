"""Quarantine policy: flagged documents are inactive until a human reviews them."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from support_agent.rag.ingest import document_status_for_flags
from support_agent.rag.retriever import search_documents


class _Embedder:
    name = "fake-hashing-256"
    model = "fake-hashing-256"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1] * 1536 for _ in texts]


class _Session:
    def __init__(self) -> None:
        self.statement: Any = None

    async def execute(self, statement: Any) -> Any:
        self.statement = statement
        return SimpleNamespace(all=lambda: [])


def test_flagged_document_starts_quarantined() -> None:
    assert document_status_for_flags(["instruction_override"]) == "quarantined"
    assert document_status_for_flags([]) == "active"


@pytest.mark.asyncio
async def test_retrieval_filters_out_inactive_documents() -> None:
    session = _Session()
    await search_documents(
        session,  # type: ignore[arg-type]
        query="refund window",
        embedder=_Embedder(),  # type: ignore[arg-type]
        top_k=6,
        min_score=0.15,
        viewer_id="alice",
    )
    assert session.statement is not None
    assert "documents.status" in str(session.statement)
