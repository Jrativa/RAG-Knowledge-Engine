import os

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from psycopg.errors import InsufficientPrivilege
from pydantic import AliasChoices, Field, SecretStr
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from knowledge_engine.core.config import DatabaseSettings
from knowledge_engine.core.database import create_database_engine
from knowledge_engine.main import create_app


class IntegrationDatabaseSettings(DatabaseSettings):
    port: int = Field(
        default=55432,
        ge=1,
        le=65535,
        validation_alias=AliasChoices("KE_DB_PORT", "KE_DB_HOST_PORT"),
    )
    password: SecretStr = Field(
        min_length=1,
        validation_alias=AliasChoices("KE_DB_PASSWORD", "KE_RUNTIME_PASSWORD"),
    )


def integration_migration_password() -> SecretStr:
    password = os.environ.get(
        "KE_TEST_MIGRATION_PASSWORD", os.environ.get("KE_MIGRATION_PASSWORD")
    )
    if not password:
        pytest.fail("Set KE_TEST_MIGRATION_PASSWORD or KE_MIGRATION_PASSWORD")
    return SecretStr(password)


@pytest.mark.parametrize(
    ("published_port", "expected_port"), [(None, 55432), ("43210", 43210)]
)
def test_integration_settings_from_compose(
    monkeypatch: pytest.MonkeyPatch, published_port: str | None, expected_port: int
) -> None:
    for variable in ("KE_DB_PORT", "KE_DB_PASSWORD", "KE_TEST_MIGRATION_PASSWORD"):
        monkeypatch.delenv(variable, raising=False)
    if published_port is None:
        monkeypatch.delenv("KE_DB_HOST_PORT", raising=False)
    else:
        monkeypatch.setenv("KE_DB_HOST_PORT", published_port)
    monkeypatch.setenv("KE_RUNTIME_PASSWORD", "compose:$runtime#password")
    monkeypatch.setenv("KE_MIGRATION_PASSWORD", "compose migration password")

    settings = IntegrationDatabaseSettings()

    assert settings.port == expected_port
    assert settings.password == SecretStr("compose:$runtime#password")
    assert integration_migration_password() == SecretStr("compose migration password")


def test_integration_settings_explicit_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KE_DB_HOST_PORT", "43210")
    monkeypatch.setenv("KE_RUNTIME_PASSWORD", "compose-runtime")
    monkeypatch.setenv("KE_MIGRATION_PASSWORD", "compose-migration")
    monkeypatch.setenv("KE_DB_HOST", "db.example.test")
    monkeypatch.setenv("KE_DB_PORT", "5432")
    monkeypatch.setenv("KE_DB_NAME", "test-db")
    monkeypatch.setenv("KE_DB_USER", "test-user")
    monkeypatch.setenv("KE_DB_PASSWORD", "explicit-runtime")
    monkeypatch.setenv("KE_TEST_MIGRATION_PASSWORD", "explicit-migration")

    settings = IntegrationDatabaseSettings()

    assert settings.url().host == "db.example.test"
    assert settings.url().port == 5432
    assert settings.url().database == "test-db"
    assert settings.url().username == "test-user"
    assert settings.password == SecretStr("explicit-runtime")
    assert integration_migration_password() == SecretStr("explicit-migration")


@pytest.mark.integration
def test_postgres_migration_and_runtime_privileges() -> None:
    runtime = IntegrationDatabaseSettings()

    migrator = runtime.model_copy(
        update={"user": "ke_migrate", "password": integration_migration_password()}
    )
    expected_heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()
    migration_engine = create_database_engine(migrator)
    runtime_engine = create_database_engine(runtime)
    try:
        with migration_engine.connect() as connection:
            actual_heads = connection.scalars(
                text("SELECT version_num FROM ke_migrations.alembic_version")
            )
            assert set(actual_heads) == set(expected_heads)

        with runtime_engine.connect() as connection:
            role = connection.execute(
                text(
                    """
                    SELECT rolname, rolsuper, rolcreatedb, rolcreaterole,
                           rolreplication, rolbypassrls,
                           pg_has_role('ke_migrate', 'MEMBER')
                    FROM pg_catalog.pg_roles
                    WHERE rolname = current_user
                    """
                )
            ).one()
            assert tuple(role) == (
                runtime.user,
                False,
                False,
                False,
                False,
                False,
                False,
            )
            assert (
                connection.scalar(
                    text(
                        """
                    SELECT pg_get_userbyid(nspowner)
                    FROM pg_catalog.pg_namespace
                    WHERE nspname = 'knowledge_engine'
                    """
                    )
                )
                == "ke_migrate"
            )
            assert connection.scalar(text("SELECT '[1,2]'::vector::text")) == "[1,2]"

        for statement in (
            "CREATE TABLE knowledge_engine.integration_permission_probe (id integer)",
            "CREATE TABLE public.integration_permission_probe (id integer)",
            "SELECT version_num FROM ke_migrations.alembic_version",
        ):
            with runtime_engine.connect() as connection:
                with pytest.raises(ProgrammingError) as denied:
                    connection.execute(text(statement))
                assert isinstance(denied.value.orig, InsufficientPrivilege)

        with TestClient(create_app(runtime)) as client:
            response = client.get("/health/ready")
            assert response.status_code == 200
            assert response.json() == {"status": "ok"}
    finally:
        migration_engine.dispose()
        runtime_engine.dispose()
