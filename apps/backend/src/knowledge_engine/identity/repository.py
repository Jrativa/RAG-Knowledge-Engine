from sqlalchemy import Engine, text

from knowledge_engine.identity.principal import HumanPrincipal, VerifiedHuman

_RESOLVE_HUMAN = text(
    """
    SELECT id, email, display_name
    FROM knowledge_engine.resolve_human_user(
        :issuer, :subject, :email, :display_name, :allow_jit
    )
    """
)


def resolve_human(
    engine: Engine, identity: VerifiedHuman, *, allow_jit: bool
) -> HumanPrincipal | None:
    with (
        engine.connect().execution_options(
            isolation_level="READ COMMITTED"
        ) as connection,
        connection.begin(),
    ):
        row = connection.execute(
            _RESOLVE_HUMAN,
            {
                "issuer": identity.issuer,
                "subject": identity.subject,
                "email": identity.email,
                "display_name": identity.display_name,
                "allow_jit": allow_jit,
            },
        ).one_or_none()
        if row is None:
            return None
        return HumanPrincipal(id=row.id, email=row.email, display_name=row.display_name)
