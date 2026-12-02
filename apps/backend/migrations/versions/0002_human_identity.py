"""Create the human identity store and its restricted resolver."""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE knowledge_engine.users (
            id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
            issuer text COLLATE "C" NOT NULL CHECK (length(issuer) BETWEEN 1 AND 1024),
            subject text COLLATE "C" NOT NULL CHECK (length(subject) BETWEEN 1 AND 255),
            email text CHECK (length(email) BETWEEN 1 AND 254),
            display_name text CHECK (length(display_name) BETWEEN 1 AND 200),
            status text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'suspended')),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
            updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
            UNIQUE (issuer, subject)
        )
        """
    )
    op.execute("REVOKE ALL ON knowledge_engine.users FROM PUBLIC, ke_runtime")
    op.execute(
        """
        CREATE FUNCTION knowledge_engine.resolve_human_user(
            trusted_issuer text,
            trusted_subject text,
            profile_email text,
            profile_name text,
            allow_jit boolean
        )
        RETURNS TABLE (id uuid, email text, display_name text)
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF allow_jit THEN
                INSERT INTO knowledge_engine.users
                    (issuer, subject, email, display_name)
                SELECT trusted_issuer, trusted_subject, profile_email, profile_name
                WHERE NOT EXISTS (
                    SELECT 1 FROM knowledge_engine.users AS u
                    WHERE u.issuer = trusted_issuer AND u.subject = trusted_subject
                )
                ON CONFLICT (issuer, subject) DO NOTHING;
            END IF;

            RETURN QUERY
                SELECT u.id, u.email, u.display_name
                FROM knowledge_engine.users AS u
                WHERE u.issuer = trusted_issuer AND u.subject = trusted_subject
                  AND u.status = 'active';
        END;
        $$
        """
    )
    op.execute(
        "REVOKE ALL ON FUNCTION knowledge_engine.resolve_human_user"
        "(text, text, text, text, boolean) FROM PUBLIC, ke_runtime"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION knowledge_engine.resolve_human_user"
        "(text, text, text, text, boolean) TO ke_runtime"
    )


def downgrade() -> None:
    op.execute(
        "DROP FUNCTION knowledge_engine.resolve_human_user"
        "(text, text, text, text, boolean)"
    )
    op.execute("DROP TABLE knowledge_engine.users")
