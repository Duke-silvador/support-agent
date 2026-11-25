"""Re-assert least-privilege app grants on every migration run

Revision ID: 0005_app_grants
Revises: 0004_audit_events
Create Date: 2026-11-25

The Postgres init script runs only on first volume initialisation. A schema
rebuild (or a restored database) loses table grants and default privileges, so
the migration role repairs them on every upgrade. audit_events stays
SELECT/INSERT only for the app role.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

from alembic import op

revision: str = "0005_app_grants"
down_revision: str | None = "0004_audit_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.environ.get("APP_DB_USER", "support_app")
_MIGRATOR_ROLE = os.environ.get("MIGRATE_DB_USER", "support_migrator")


def _quoted_role(role: str, variable: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise ValueError(f"{variable} is not a valid PostgreSQL role identifier")
    return f'"{role}"'


def upgrade() -> None:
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
    # Re-assert the stricter rule after the broad table grant.
    op.execute(f"REVOKE UPDATE, DELETE ON TABLE audit_events FROM {app}")
    op.execute(f"GRANT SELECT, INSERT ON TABLE audit_events TO {app}")


def downgrade() -> None:
    # Grants are repaired by design; no schema object is removed here.
    return None
