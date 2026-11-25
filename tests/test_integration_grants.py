"""Integration tests: app DML grants survive a schema rebuild (migration 0005)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text

from support_agent.core.redis import close_redis
from support_agent.db.session import dispose_engine, get_engine

pytestmark = pytest.mark.integration

_APP_ROLE = os.environ.get("APP_DB_USER", "support_app")
_MIGRATOR_ROLE = os.environ.get("MIGRATE_DB_USER", "support_migrator")
_TABLES = ("documents", "chunks", "approvals", "escalation_outbox")


@pytest.fixture(autouse=True)
async def _reset_io() -> AsyncIterator[None]:
    await dispose_engine()
    await close_redis()
    yield
    await dispose_engine()
    await close_redis()


async def _privilege(table: str, privilege: str) -> bool:
    engine = get_engine()
    async with engine.connect() as connection:
        result = await connection.execute(
            text("SELECT has_table_privilege(:role, :table, :priv)"),
            {"role": _APP_ROLE, "table": f"public.{table}", "priv": privilege},
        )
        return bool(result.scalar_one())


async def test_app_role_has_dml_on_all_business_tables() -> None:
    for table in _TABLES:
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert await _privilege(table, privilege), f"{_APP_ROLE} lacks {privilege} on {table}"


async def test_app_role_cannot_modify_audit_history() -> None:
    assert await _privilege("audit_events", "SELECT")
    assert await _privilege("audit_events", "INSERT")
    assert not await _privilege("audit_events", "UPDATE")
    assert not await _privilege("audit_events", "DELETE")


async def test_default_privileges_cover_future_tables() -> None:
    engine = get_engine()
    async with engine.connect() as connection:
        result = await connection.execute(
            text("""
                SELECT DISTINCT a.privilege_type
                FROM pg_default_acl d
                JOIN pg_namespace n ON n.oid = d.defaclnamespace
                JOIN pg_roles owner ON owner.oid = d.defaclrole
                CROSS JOIN LATERAL aclexplode(d.defaclacl) a
                JOIN pg_roles grantee ON grantee.oid = a.grantee
                WHERE n.nspname = 'public'
                  AND owner.rolname = :migrator
                  AND grantee.rolname = :app
            """),
            {"migrator": _MIGRATOR_ROLE, "app": _APP_ROLE},
        )
        granted = set(result.scalars().all())
    assert {"SELECT", "INSERT", "UPDATE", "DELETE"} <= granted
