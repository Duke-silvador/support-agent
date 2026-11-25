"""Unit tests for the append-only audit row builder (no database needed)."""

from __future__ import annotations

from pydantic import SecretStr

from support_agent.core.config import Settings
from support_agent.db.audit import _context, actor_sub_hash, record_audit


def test_denial_context_separates_reads_from_writes() -> None:
    document = "/documents/11111111-1111-1111-1111-111111111111"
    approval = "/approvals/22222222-2222-2222-2222-222222222222"
    assert _context("GET", document) == ("document.read", "document")
    assert _context("POST", "/documents") == ("document.upload", "document")
    assert _context("DELETE", document) == ("document.delete", "document")
    assert _context("GET", approval) == ("approval.read", "approval")
    assert _context("POST", approval) == ("approval.decide", "approval")
    assert _context("POST", f"{approval}/dispatch") == ("approval.dispatch", "approval")
    assert _context("GET", "/health/details") == ("health.details", "health")
    assert _context("GET", "/documents") is None


def test_actor_hash_is_truncated_and_never_raw() -> None:
    digest = actor_sub_hash("operator-1@example.com", salt="unit-pepper")
    assert len(digest) == 16
    assert "operator-1" not in digest
    assert "@" not in digest
    assert digest == actor_sub_hash("operator-1@example.com", salt="unit-pepper")
    assert digest != actor_sub_hash("operator-2@example.com", salt="unit-pepper")


class _CaptureSession:
    def __init__(self) -> None:
        self.rows: list[object] = []

    def add(self, row: object) -> None:
        self.rows.append(row)


async def test_record_audit_writes_only_hashed_actor() -> None:
    session = _CaptureSession()
    settings = Settings(audit_hash_salt=SecretStr("unit-pepper"))
    await record_audit(
        session,  # type: ignore[arg-type]
        actor_sub="user-secret@example.com",
        action="document.upload",
        resource_type="document",
        resource_id="11111111-1111-1111-1111-111111111111",
        outcome="ok",
        settings=settings,
    )
    row = session.rows[0]
    assert row.actor_sub_hash == actor_sub_hash(  # type: ignore[attr-defined]
        "user-secret@example.com", salt="unit-pepper"
    )
    assert "user-secret" not in row.actor_sub_hash  # type: ignore[attr-defined]
    assert row.action == "document.upload"  # type: ignore[attr-defined]
    assert row.outcome == "ok"  # type: ignore[attr-defined]
