"""Security audit events: truncated actor hashes, never raw identities or text.

Success events are added to the caller's session so they commit atomically with
the change they describe. Denials use their own short-lived session because the
original request transaction has already been aborted by the HTTPException.
"""

from __future__ import annotations

import hashlib
import logging
from uuid import UUID

from fastapi import HTTPException, Request
from opentelemetry import trace
from sqlalchemy.ext.asyncio import AsyncSession

from support_agent.core.config import Settings, get_settings
from support_agent.db.models import AuditEvent
from support_agent.db.session import get_session_factory

logger = logging.getLogger(__name__)

HASH_HEX_LEN = 16
ANONYMOUS = "anonymous"


def _salt(settings: Settings | None) -> str:
    config = settings or get_settings()
    secret = config.audit_hash_salt
    return secret.get_secret_value() if secret is not None else ""


def actor_sub_hash(actor_sub: str, *, salt: str | None = None) -> str:
    """Truncated SHA-256 of a peppered subject. Never returns the raw subject.

    When ``salt`` is omitted the configured ``AUDIT_HASH_SALT`` is used, so a
    caller comparing against a stored row gets the same digest as ``record_audit``.
    Pass an explicit empty string only for an intentionally unsalted legacy hash.
    """
    effective_salt = _salt(None) if salt is None else salt
    return hashlib.sha256(f"{effective_salt}:{actor_sub}".encode()).hexdigest()[:HASH_HEX_LEN]


def current_trace_id() -> str | None:
    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return None
    return format(span_context.trace_id, "032x")


async def record_audit(
    session: AsyncSession,
    *,
    actor_sub: str,
    action: str,
    resource_type: str,
    outcome: str,
    resource_id: str | None = None,
    settings: Settings | None = None,
) -> None:
    """Append one row. The caller owns the commit (atomic with the decision)."""
    session.add(
        AuditEvent(
            actor_sub_hash=actor_sub_hash(actor_sub, salt=_salt(settings)),
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            trace_id=current_trace_id(),
        )
    )


def _context(method: str, path: str) -> tuple[str, str] | None:
    """Map a denial to its exact operation — reads must not look like writes."""
    parts = [part for part in path.split("/") if part]
    if parts[:1] == ["documents"]:
        if method == "POST" and len(parts) == 1:
            # Visibility lives in the multipart body; a denied public upload is
            # still recorded as an attempted document write, never as a publish.
            return "document.upload", "document"
        if method == "DELETE" and len(parts) == 2:
            return "document.delete", "document"
        if method == "GET" and len(parts) == 2:
            return "document.read", "document"
        if method == "POST" and len(parts) == 3 and parts[2] == "review":
            # A denial is a different event from a recorded review decision, so
            # the two never collapse into one action when auditing a review.
            return "document.review_denied", "document"
        return None
    if parts[:1] == ["approvals"]:
        if method == "POST" and len(parts) == 2:
            # A denied attempt is a generic decision attempt; successful
            # decisions are recorded separately as approve/reject.
            return "approval.decide", "approval"
        if method == "POST" and len(parts) == 3 and parts[2] == "dispatch":
            return "approval.dispatch", "approval"
        if method == "GET" and len(parts) == 2:
            return "approval.read", "approval"
        return None
    if method == "GET" and path == "/health/details":
        return "health.details", "health"
    return None


def _resource_id(path: str) -> str | None:
    parts = [part for part in path.split("/") if part]
    if len(parts) < 2:
        return None
    candidate = parts[1]
    try:
        return str(UUID(candidate))
    except ValueError:
        return None


async def record_denial(request: Request, exc: HTTPException) -> None:
    """Record 401/403 denials on audited document and approval paths.

    404 is intentionally not audited: it collapses "unknown" and "not visible"
    to prevent resource enumeration, so there is no confirmed target to record.
    """
    if exc.status_code not in (401, 403):
        return
    context = _context(request.method.upper(), request.url.path)
    if context is None:
        return
    action, resource_type = context
    identity = getattr(request.state, "identity", None)
    actor = identity.user_id if identity is not None else ANONYMOUS
    try:
        factory = get_session_factory()
        async with factory() as session:
            await record_audit(
                session,
                actor_sub=actor,
                action=action,
                resource_type=resource_type,
                resource_id=_resource_id(request.url.path),
                outcome=f"denied_{exc.status_code}",
            )
            await session.commit()
    except Exception:
        # Auditing must never turn a denial into a 500 or leak actor data.
        logger.warning("audit denial write failed", exc_info=True)
