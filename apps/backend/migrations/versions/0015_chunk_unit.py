"""Record whether an indexing profile chunks by model tokens or characters."""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_OLD = {
    "create_knowledge_base": (
        "uuid, text, text, integer, text, text, integer, integer, integer"
    ),
    "publish_indexing_profile": (
        "uuid, uuid, integer, text, text, integer, integer, integer"
    ),
}
_NEW = {name: f"{types}, text" for name, types in _OLD.items()}


def _functions(*, with_unit: bool) -> None:
    unit_parameter = ", unit text" if with_unit else ""
    unit_column = ", chunk_unit" if with_unit else ""
    unit_value = ", unit" if with_unit else ""
    op.execute(f"""
        CREATE FUNCTION knowledge_engine.create_knowledge_base(
            scope_id uuid, kb_name text, kb_description text, top_k integer,
            model_id text, model_revision text, dimensions integer,
            size_in_tokens integer, overlap_in_tokens integer{unit_parameter}
        )
        RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE kb_id uuid;
        BEGIN
            IF knowledge_engine.workspace_write_role(
                scope_id, NULL, 'knowledge_bases:create'
            ) IS NULL THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE = 'KE403'; END IF;
            INSERT INTO knowledge_engine.knowledge_bases (
                workspace_id, name, description, retrieval_top_k
            ) VALUES (scope_id, kb_name, kb_description, top_k) RETURNING id INTO kb_id;
            INSERT INTO knowledge_engine.knowledge_base_indexing_profiles (
                workspace_id, knowledge_base_id, version, embedding_model_id,
                embedding_model_revision, embedding_dimensions,
                chunk_size, chunk_overlap{unit_column}
            ) VALUES (
                scope_id, kb_id, 1, model_id,
                model_revision, dimensions, size_in_tokens, overlap_in_tokens
                {unit_value}
            );
            RETURN kb_id;
        END;
        $$;

        CREATE FUNCTION knowledge_engine.publish_indexing_profile(
            scope_id uuid, kb_id uuid, expected_version integer,
            model_id text, model_revision text, dimensions integer,
            size_in_tokens integer, overlap_in_tokens integer{unit_parameter}
        )
        RETURNS integer LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE current_version integer;
        BEGIN
            IF knowledge_engine.workspace_write_role(
                scope_id, NULL, 'knowledge_bases:update'
            ) IS NULL THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE = 'KE403'; END IF;
            SELECT kb.current_indexing_version INTO current_version
            FROM knowledge_engine.knowledge_bases AS kb
            WHERE kb.workspace_id = scope_id AND kb.id = kb_id FOR NO KEY UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Knowledge base not found' USING ERRCODE = 'KE404';
            END IF;
            IF expected_version IS DISTINCT FROM current_version THEN
                RAISE EXCEPTION 'Expected indexing version is stale'
                    USING ERRCODE = 'KE409';
            END IF;
            INSERT INTO knowledge_engine.knowledge_base_indexing_profiles (
                workspace_id, knowledge_base_id, version, embedding_model_id,
                embedding_model_revision, embedding_dimensions,
                chunk_size, chunk_overlap{unit_column}
            ) VALUES (
                scope_id, kb_id, current_version + 1, model_id,
                model_revision, dimensions, size_in_tokens, overlap_in_tokens
                {unit_value}
            );
            UPDATE knowledge_engine.knowledge_bases SET current_indexing_version =
                current_version + 1 WHERE workspace_id = scope_id AND id = kb_id;
            RETURN current_version + 1;
        END;
        $$;
    """)
    for name, types in (_NEW if with_unit else _OLD).items():
        op.execute(
            f"REVOKE ALL ON FUNCTION knowledge_engine.{name}({types}) FROM PUBLIC"
        )
        op.execute(
            f"GRANT EXECUTE ON FUNCTION knowledge_engine.{name}({types}) TO ke_runtime"
        )


def _drop(signatures: dict[str, str]) -> None:
    for name, types in signatures.items():
        op.execute(f"DROP FUNCTION knowledge_engine.{name}({types})")


def upgrade() -> None:
    op.execute("""
        ALTER TABLE knowledge_engine.knowledge_base_indexing_profiles
            ADD COLUMN chunk_unit text NOT NULL DEFAULT 'tokens'
            CHECK (chunk_unit IN ('tokens', 'characters'));
    """)
    _drop(_OLD)
    _functions(with_unit=True)


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM knowledge_engine.knowledge_base_indexing_profiles
                WHERE chunk_unit <> 'tokens'
            ) THEN
                RAISE EXCEPTION 'Delete knowledge bases with character profiles first';
            END IF;
        END
        $$;
    """)
    _drop(_NEW)
    _functions(with_unit=False)
    op.execute("""
        ALTER TABLE knowledge_engine.knowledge_base_indexing_profiles
            DROP COLUMN chunk_unit;
    """)
