"""Monotonic corpus revision for cache invalidation on review

Revision ID: 0007_document_updated_at
Revises: 0006_document_status
Create Date: 2026-11-26

A review changes document membership without changing the count, so the answer
cache needs a timestamp that advances on every decision. Held-count alone can
return to the same value after opposite decisions and serve stale answers.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

from alembic import op

revision: str = "0007_document_updated_at"
down_revision: str | None = "0006_document_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.environ.get("APP_DB_USER", "support_app")
_MIGRATOR_ROLE = os.environ.get("MIGRATE_DB_USER", "support_migrator")


def _quoted_role(role: str, variable: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise ValueError(f"{variable} is not a valid PostgreSQL role identifier")
    return f'"{role}"'


def upgrade() -> None:
    op.execute("ALTER TABLE documents ADD COLUMN updated_at TIMESTAMPTZ NOT NULL DEFAULT now()")
    app = _quoted_role(_APP_ROLE, "APP_DB_USER")
    migrator = _quoted_role(_MIGRATOR_ROLE, "MIGRATE_DB_USER")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {app}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {app}")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {app}")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {migrator} IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {app}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {migrator} IN SCHEMA public "
        f"GRANT USAGE, SELECT ON SEQUENCES TO {app}"
    )
    op.execute(f"REVOKE UPDATE, DELETE ON TABLE audit_events FROM {app}")
    op.execute(f"GRANT SELECT, INSERT ON TABLE audit_events TO {app}")


def downgrade() -> None:
    op.execute("ALTER TABLE documents DROP COLUMN updated_at")
