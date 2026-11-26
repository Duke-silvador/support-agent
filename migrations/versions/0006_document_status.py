"""Quarantine flagged documents until an operator reviews them

Revision ID: 0006_document_status
Revises: 0005_app_grants
Create Date: 2026-11-26

Retrieval only returns `status='active'` documents. Existing rows stay active;
new uploads with injection_flags are inserted as `quarantined`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

from alembic import op

revision: str = "0006_document_status"
down_revision: str | None = "0005_app_grants"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.environ.get("APP_DB_USER", "support_app")
_MIGRATOR_ROLE = os.environ.get("MIGRATE_DB_USER", "support_migrator")


def _quoted_role(role: str, variable: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise ValueError(f"{variable} is not a valid PostgreSQL role identifier")
    return f'"{role}"'


def upgrade() -> None:
    op.execute("ALTER TABLE documents ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'active'")
    # Rows uploaded before this release already carry injection signals: they
    # must not become searchable just because the column defaults to active.
    op.execute("UPDATE documents SET status = 'quarantined' WHERE injection_flags <> '[]'::jsonb")
    op.execute(
        "ALTER TABLE documents ADD CONSTRAINT ck_documents_status "
        "CHECK (status IN ('active', 'quarantined', 'rejected'))"
    )
    op.create_index("ix_documents_status", "documents", ["status"])
    # A rebuilt schema loses grants; re-assert them just like 0005 does.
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
    op.drop_index("ix_documents_status", table_name="documents")
    op.execute("ALTER TABLE documents DROP CONSTRAINT ck_documents_status")
    op.execute("ALTER TABLE documents DROP COLUMN status")
