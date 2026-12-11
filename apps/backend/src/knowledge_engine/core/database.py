from sqlalchemy import Engine, create_engine, text

from knowledge_engine.core.config import DatabaseSettings

READINESS_QUERY = text(
    """
    SELECT EXISTS (
        SELECT FROM pg_catalog.pg_extension WHERE extname = 'vector'
    ) AND EXISTS (
        SELECT FROM pg_catalog.pg_namespace
        WHERE nspname = 'knowledge_engine'
          AND pg_catalog.has_schema_privilege(oid, 'USAGE')
    )
    """
)


def create_database_engine(
    settings: DatabaseSettings, *, statement_timeout_ms: int = 2000
) -> Engine:
    return create_engine(
        settings.url(),
        pool_pre_ping=True,
        pool_timeout=2,
        connect_args={
            "connect_timeout": 3,
            "options": f"-c statement_timeout={statement_timeout_ms}",
        },
        hide_parameters=True,
    )


def database_is_ready(engine: Engine) -> bool:
    with engine.connect() as connection:
        return connection.scalar(READINESS_QUERY) is True
