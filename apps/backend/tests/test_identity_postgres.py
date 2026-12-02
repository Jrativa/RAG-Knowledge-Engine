import os
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from alembic import command
from alembic.config import Config
from psycopg.errors import InsufficientPrivilege, UniqueViolation
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from knowledge_engine.core.config import DatabaseSettings
from knowledge_engine.core.database import create_database_engine, database_is_ready
from knowledge_engine.identity.principal import HumanPrincipal, VerifiedHuman
from knowledge_engine.identity.repository import resolve_human

pytestmark = [pytest.mark.integration, pytest.mark.identity_integration]
ISSUER = "https://identity.example.test"


@pytest.fixture(scope="module")
def database_engines() -> Iterator[tuple[Engine, Engine]]:
    settings = DatabaseSettings()
    expected = os.environ.get("KE_IDENTITY_TEST_DATABASE", "")
    if (
        not re.fullmatch(r"ke_identity_test_[a-z0-9]+", expected)
        or settings.name != expected
        or settings.host != "127.0.0.1"
        or settings.user != "ke_runtime"
    ):
        pytest.fail("Use make integration-identity to provision an isolated database")

    runtime = create_database_engine(settings)
    with pytest.MonkeyPatch.context() as migration_env:
        migration_env.setenv("KE_DB_USER", "ke_migrate")
        migration_env.setenv("KE_DB_PASSWORD", os.environ["KE_TEST_MIGRATION_PASSWORD"])
        owner = create_database_engine(DatabaseSettings())
        try:
            with owner.connect() as connection:
                assert connection.scalar(text("SELECT current_database()")) == expected
                assert (
                    connection.scalar(
                        text("SELECT to_regclass('ke_migrations.alembic_version')")
                    )
                    is None
                )

            alembic = Config("alembic.ini")
            command.upgrade(alembic, "0001")
            assert database_is_ready(runtime)
            with owner.connect() as connection:
                assert (
                    connection.scalar(
                        text("SELECT to_regclass('knowledge_engine.users')")
                    )
                    is None
                )
            command.upgrade(alembic, "head")
        except BaseException:
            runtime.dispose()
            owner.dispose()
            raise
    try:
        yield runtime, owner
    finally:
        runtime.dispose()
        owner.dispose()


def test_exact_identity_enrollment_suspension_and_profile(
    database_engines: tuple[Engine, Engine],
) -> None:
    runtime, owner = database_engines
    identity = VerifiedHuman(ISSUER, "enrolled", "mail@example.test", "First")
    assert resolve_human(runtime, identity, allow_jit=False) is None
    with owner.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO knowledge_engine.users
                    (issuer, subject, email, display_name)
                VALUES (:issuer, :subject, :email, :display_name)
                """
            ),
            {
                "issuer": identity.issuer,
                "subject": identity.subject,
                "email": identity.email,
                "display_name": identity.display_name,
            },
        )
    first = resolve_human(runtime, identity, allow_jit=False)
    assert first is not None
    assert (
        resolve_human(runtime, VerifiedHuman(ISSUER, "Enrolled"), allow_jit=False)
        is None
    )
    different_issuer = VerifiedHuman(ISSUER + "/", identity.subject, identity.email)
    separate = resolve_human(runtime, different_issuer, allow_jit=True)
    assert separate is not None
    assert separate.id != first.id

    changed_profile = VerifiedHuman(ISSUER, identity.subject, "new@example.test", "New")
    assert resolve_human(runtime, changed_profile, allow_jit=True) == first
    with owner.begin() as connection:
        with pytest.raises(IntegrityError) as duplicate:
            connection.execute(
                text(
                    """
                    INSERT INTO knowledge_engine.users (issuer, subject)
                    VALUES (:issuer, :subject)
                    """
                ),
                {"issuer": identity.issuer, "subject": identity.subject},
            )
        assert isinstance(duplicate.value.orig, UniqueViolation)
    with owner.begin() as connection:
        connection.execute(
            text(
                """
                UPDATE knowledge_engine.users
                SET status = 'suspended', updated_at = now()
                WHERE issuer = :issuer AND subject = :subject
                """
            ),
            {"issuer": identity.issuer, "subject": identity.subject},
        )
    assert resolve_human(runtime, identity, allow_jit=False) is None
    assert resolve_human(runtime, identity, allow_jit=True) is None


def test_concurrent_jit_resolves_one_user(
    database_engines: tuple[Engine, Engine],
) -> None:
    runtime, owner = database_engines
    identity = VerifiedHuman(ISSUER, "concurrent")
    first_calls = Barrier(4)

    def provision() -> HumanPrincipal | None:
        first_calls.wait(timeout=5)
        return resolve_human(runtime, identity, allow_jit=True)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(provision) for _ in range(4)]
        results = [future.result(timeout=10) for future in futures]
    assert results[0] is not None
    assert results == [results[0]] * 4
    with owner.connect() as connection:
        assert (
            connection.scalar(
                text(
                    "SELECT count(*) FROM knowledge_engine.users "
                    "WHERE issuer = :issuer AND subject = :subject"
                ),
                {"issuer": identity.issuer, "subject": identity.subject},
            )
            == 1
        )


def test_runtime_can_only_use_identity_resolver(
    database_engines: tuple[Engine, Engine],
) -> None:
    runtime, owner = database_engines
    for statement in (
        "SELECT * FROM knowledge_engine.users",
        "INSERT INTO knowledge_engine.users (issuer, subject) VALUES ('x', 'y')",
        "UPDATE knowledge_engine.users SET status = 'active'",
        "DELETE FROM knowledge_engine.users",
        "SET ROLE ke_migrate",
    ):
        with runtime.connect() as connection:
            with pytest.raises(ProgrammingError) as denied:
                connection.execute(text(statement))
            assert isinstance(denied.value.orig, InsufficientPrivilege)
    with owner.connect() as connection:
        metadata = connection.execute(
            text(
                """
                SELECT pg_get_userbyid(proowner), prosecdef, proconfig
                FROM pg_proc
                WHERE oid = 'knowledge_engine.resolve_human_user'
                    '(text,text,text,text,boolean)'::regprocedure
                """
            )
        ).one()
        assert tuple(metadata) == (
            "ke_migrate",
            True,
            ["search_path=pg_catalog, pg_temp"],
        )
        assert (
            connection.scalar(
                text(
                    """
                SELECT EXISTS (
                    SELECT 1 FROM pg_proc AS p,
                        LATERAL aclexplode(
                            coalesce(p.proacl, acldefault('f', p.proowner))
                        )
                    WHERE p.proname = 'resolve_human_user' AND grantee = 0
                        AND privilege_type = 'EXECUTE'
                )
                """
                )
            )
            is False
        )
