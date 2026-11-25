"""Integration tests: audit rows and DB-level immutability (need Postgres+Redis)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from support_agent.api.app import app
from support_agent.core.redis import close_redis
from support_agent.db.audit import actor_sub_hash
from support_agent.db.models import Approval, AuditEvent
from support_agent.db.session import dispose_engine, get_engine, get_session_factory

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


def _upload(
    name: str = "audit.md", visibility: str = "private"
) -> tuple[dict[str, tuple[str, bytes, str]], dict[str, str]]:
    # Unique payload per call: the corpus survives between local runs, and a
    # duplicate would return 200 instead of the 201 this test asserts.
    body = f"# Audit test\nRefunds within 30 days. Run {uuid4().hex}.".encode()
    files = {"file": (name, body, "text/markdown")}
    return files, {"visibility": visibility}


async def _events(action: str, resource_id: str | None = None) -> list[AuditEvent]:
    factory = get_session_factory()
    async with factory() as session:
        stmt = select(AuditEvent).where(AuditEvent.action == action)
        if resource_id is not None:
            stmt = stmt.where(AuditEvent.resource_id == resource_id)
        return list((await session.scalars(stmt)).all())


async def test_upload_delete_and_publish_denial_are_audited(client: httpx.AsyncClient) -> None:
    files, data = _upload()
    response = await client.post(
        "/documents", files=files, data=data, headers={"X-User-ID": "audit-user"}
    )
    assert response.status_code == 201, response.text
    document_id = response.json()["document_id"]

    uploads = await _events("document.upload", document_id)
    assert len(uploads) == 1
    assert uploads[0].actor_sub_hash == actor_sub_hash("audit-user")
    assert uploads[0].outcome == "ok"

    deleted = await client.delete(f"/documents/{document_id}", headers={"X-User-ID": "audit-user"})
    assert deleted.status_code == 204, deleted.text
    assert len(await _events("document.delete", document_id)) == 1

    files, data = _upload(name="audit-public.md", visibility="public")
    denied = await client.post(
        "/documents", files=files, data=data, headers={"X-User-ID": "audit-user"}
    )
    assert denied.status_code == 403
    denials = await _events("document.upload")
    assert any(row.outcome == "denied_403" for row in denials)

    blob = " ".join(
        str(value)
        for row in uploads
        for value in (row.actor_sub_hash, row.action, row.resource_id, row.outcome)
    )
    assert "audit-user" not in blob
    assert "Refunds within 30 days" not in blob


async def test_read_denials_are_not_recorded_as_writes(client: httpx.AsyncClient) -> None:
    document_id = str(uuid4())
    approval_id = str(uuid4())

    denied_document = await client.get(f"/documents/{document_id}")
    assert denied_document.status_code == 401
    assert len(await _events("document.read", document_id)) == 1
    assert await _events("document.upload", document_id) == []

    denied_approval = await client.get(f"/approvals/{approval_id}")
    assert denied_approval.status_code == 401
    assert len(await _events("approval.read", approval_id)) == 1
    assert await _events("approval.decide", approval_id) == []

    denied_details = await client.get(
        "/health/details", headers={"X-User-ID": "health-denied-user"}
    )
    assert denied_details.status_code == 403
    assert any(row.outcome == "denied_403" for row in await _events("health.details"))


async def test_public_publish_is_audited(client: httpx.AsyncClient) -> None:
    files, data = _upload(name="audit-published.md", visibility="public")
    response = await client.post(
        "/documents", files=files, data=data, headers={"X-User-ID": "operator-1"}
    )
    assert response.status_code == 201, response.text
    rows = await _events("document.publish", response.json()["document_id"])
    assert len(rows) == 1
    assert rows[0].outcome == "ok"


async def test_unauthenticated_request_is_audited(client: httpx.AsyncClient) -> None:
    files, data = _upload(name="audit-anon.md")
    response = await client.post("/documents", files=files, data=data)
    assert response.status_code == 401
    assert any(row.outcome == "denied_401" for row in await _events("document.upload"))


async def test_approval_decisions_are_audited(client: httpx.AsyncClient) -> None:
    approval_id = str(uuid4())
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            Approval(
                id=approval_id,
                status="pending",
                user_id="audit-requester",
                conversation_id="audit-conversation",
                reason="audit reason",
                summary="audit summary",
                payload={},
            )
        )
        await session.commit()

    forbidden = await client.post(
        f"/approvals/{approval_id}",
        headers={"X-User-ID": "audit-requester"},
        json={"decision": "approve"},
    )
    assert forbidden.status_code == 403
    assert any(row.outcome == "denied_403" for row in await _events("approval.decide"))

    decided = await client.post(
        f"/approvals/{approval_id}",
        headers={"X-User-ID": "operator-1"},
        json={"decision": "approve"},
    )
    assert decided.status_code == 200, decided.text
    assert any(row.outcome == "ok" for row in await _events("approval.approve"))

    dispatched = await client.post(
        f"/approvals/{approval_id}/dispatch", headers={"X-User-ID": "operator-1"}
    )
    assert dispatched.status_code == 200, dispatched.text
    dispatched_rows = await _events("approval.dispatch", approval_id)
    assert len(dispatched_rows) == 1
    assert dispatched_rows[0].actor_sub_hash == actor_sub_hash("operator-1")


async def test_reject_decision_is_audited(client: httpx.AsyncClient) -> None:
    approval_id = str(uuid4())
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            Approval(
                id=approval_id,
                status="pending",
                user_id="audit-requester",
                conversation_id="audit-conversation",
                reason="audit reason",
                summary="audit summary",
                payload={},
            )
        )
        await session.commit()
    response = await client.post(
        f"/approvals/{approval_id}",
        headers={"X-User-ID": "operator-2"},
        json={"decision": "reject"},
    )
    assert response.status_code == 200, response.text
    rows = await _events("approval.reject", approval_id)
    assert len(rows) == 1
    assert rows[0].outcome == "ok"


async def test_app_role_cannot_update_or_delete_audit_events() -> None:
    engine = get_engine()
    event_id = str(uuid4())
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO audit_events "
                "(id, actor_sub_hash, action, resource_type, resource_id, outcome) "
                "VALUES (:id, 'hash', 'test', 'test', NULL, 'ok')"
            ),
            {"id": event_id},
        )
    for statement in (
        "UPDATE audit_events SET outcome = 'tampered'",
        "DELETE FROM audit_events",
    ):
        async with engine.connect() as connection:
            with pytest.raises(DBAPIError):
                await connection.execute(text(statement))
            await connection.rollback()
