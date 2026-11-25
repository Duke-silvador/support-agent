"""audit_events: append-only security audit trail

Revision ID: 0004_audit_events
Revises: 0003_escalation_outbox
Create Date: 2026-11-25

The runtime role keeps INSERT/SELECT only. Default privileges grant UPDATE and
DELETE on new tables, so they are explicitly revoked here — a compromised app
cannot edit or erase its own audit history.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_audit_events"
down_revision: str | None = "0003_escalation_outbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.environ.get("APP_DB_USER", "support_app")


def _quoted_role(role: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise ValueError("APP_DB_USER is not a valid PostgreSQL role identifier")
    return f'"{role}"'


def upgrade() -> None:
    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor_sub_hash", sa.String(16), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource_type", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.String(128)),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("trace_id", sa.String(32)),
    )
    op.create_index("ix_audit_events_ts", "audit_events", ["ts"])
    op.create_index("ix_audit_events_action_ts", "audit_events", ["action", "ts"])

    role = _quoted_role(_APP_ROLE)
    op.execute(f"REVOKE UPDATE, DELETE ON TABLE audit_events FROM {role}")
    op.execute(f"GRANT SELECT, INSERT ON TABLE audit_events TO {role}")


def downgrade() -> None:
    op.drop_table("audit_events")
