"""Audit hash salt is mandatory outside local development."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from support_agent.core.config import Settings


def _prod(**overrides: object) -> Settings:
    return Settings(
        _env_file=None,
        environment="prod",
        auth_mode="oidc",
        oidc_issuer="https://sso.example.test",
        oidc_audience="support-agent-api",
        operator_ids="operator-1",
        **overrides,  # type: ignore[arg-type]
    )


def test_prod_refuses_to_start_without_the_salt() -> None:
    with pytest.raises(ValidationError, match="AUDIT_HASH_SALT"):
        _prod(audit_hash_salt=None)


def test_prod_refuses_a_blank_salt() -> None:
    with pytest.raises(ValidationError, match="AUDIT_HASH_SALT"):
        _prod(audit_hash_salt="   ")


def test_staging_refuses_to_start_without_the_salt() -> None:
    with pytest.raises(ValidationError, match="AUDIT_HASH_SALT"):
        Settings(_env_file=None, environment="staging", audit_hash_salt=None)


def test_prod_accepts_a_configured_salt() -> None:
    settings = _prod(audit_hash_salt="a-real-secret")
    assert settings.audit_hash_salt is not None
    assert settings.audit_hash_salt.get_secret_value() == "a-real-secret"


def test_local_keeps_the_salt_optional() -> None:
    assert (
        Settings(_env_file=None, environment="local", audit_hash_salt=None).audit_hash_salt is None
    )


def test_test_environment_also_requires_the_salt() -> None:
    with pytest.raises(ValidationError, match="AUDIT_HASH_SALT"):
        Settings(_env_file=None, environment="test", audit_hash_salt=None)
