from alembic import context
from sqlalchemy import create_engine, pool

from knowledge_engine.core.config import DatabaseSettings


def run_migrations() -> None:
    url = DatabaseSettings().url()
    if context.is_offline_mode():
        context.configure(url=url, version_table_schema="ke_migrations")
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine(url, poolclass=pool.NullPool, hide_parameters=True)
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection, version_table_schema="ke_migrations"
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
