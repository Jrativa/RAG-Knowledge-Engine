import os
import re
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import Engine, text

from knowledge_engine.core.config import DatabaseSettings
from knowledge_engine.core.database import create_database_engine


@dataclass(frozen=True)
class DisposableDatabase:
    settings: DatabaseSettings
    runtime: Engine
    owner: Engine
    migration_password: SecretStr

    def upgrade(self, revision: str) -> None:
        with pytest.MonkeyPatch.context() as env:
            env.setenv("KE_DB_USER", "ke_migrate")
            env.setenv("KE_DB_PASSWORD", self.migration_password.get_secret_value())
            command.upgrade(Config("alembic.ini"), revision)


@pytest.fixture(scope="module")
def disposable_database() -> Iterator[DisposableDatabase]:
    settings = DatabaseSettings()
    expected = os.environ.get("KE_IDENTITY_TEST_DATABASE", "")
    if (
        not re.fullmatch(r"ke_identity_test_[a-z0-9]+", expected)
        or settings.name != expected
        or settings.host != "127.0.0.1"
        or settings.user != "ke_runtime"
    ):
        pytest.fail(
            "Use an isolated integration Make target to provision the test database"
        )

    migration_password = SecretStr(os.environ["KE_TEST_MIGRATION_PASSWORD"])
    runtime = create_database_engine(settings)
    owner = create_database_engine(
        settings.model_copy(
            update={"user": "ke_migrate", "password": migration_password}
        )
    )
    try:
        with owner.connect() as connection:
            assert connection.scalar(text("SELECT current_database()")) == expected
            assert (
                connection.scalar(
                    text("SELECT to_regclass('ke_migrations.alembic_version')")
                )
                is None
            )
        yield DisposableDatabase(settings, runtime, owner, migration_password)
    finally:
        runtime.dispose()
        owner.dispose()
