"""Add bounded, workspace-scoped dense retrieval."""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_FUNCTION = (
    "knowledge_engine.dense_search("
    "uuid, uuid, text, text, integer, public.vector, uuid[], text, "
    "timestamptz, timestamptz, integer)"
)


def upgrade() -> None:
    op.execute("""
        ALTER TABLE knowledge_engine.knowledge_bases
            ADD COLUMN ranking_mode text NOT NULL DEFAULT 'dense'
            CHECK (ranking_mode IN ('dense', 'reranked'));
        GRANT UPDATE (ranking_mode) ON knowledge_engine.knowledge_bases TO ke_runtime;

        CREATE FUNCTION knowledge_engine.dense_search(
            scope_id uuid, kb_id uuid, model_id text, model_revision text,
            dimensions integer, query_vector public.vector, document_ids uuid[],
            media_type text, created_from timestamptz, created_before timestamptz,
            candidate_limit integer
        )
        RETURNS TABLE (
            document_id uuid, generation_id uuid, indexing_version integer,
            ordinal integer, filename text, content_type text, content text,
            dense_score double precision
        )
        LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $body$
        BEGIN
            IF NOT coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(scope_id), 'knowledge_bases:read'
            ), false) THEN
                RAISE EXCEPTION 'Resource not found' USING ERRCODE = 'KE404';
            END IF;
            IF candidate_limit IS NULL OR candidate_limit NOT BETWEEN 1 AND 100
                OR cardinality(document_ids) > 100 OR query_vector IS NULL
                OR dimensions IS NULL OR public.vector_dims(query_vector) <> dimensions
                OR public.vector_norm(query_vector) <= 0 THEN
                RAISE EXCEPTION 'Invalid search input' USING ERRCODE = '22023';
            END IF;
            PERFORM FROM knowledge_engine.knowledge_bases b
                WHERE b.workspace_id = scope_id AND b.id = kb_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Resource not found' USING ERRCODE = 'KE404';
            END IF;
            PERFORM FROM knowledge_engine.knowledge_bases b
                JOIN knowledge_engine.knowledge_base_indexing_profiles p
                ON p.workspace_id = b.workspace_id AND p.knowledge_base_id = b.id
                AND p.version = b.current_indexing_version
                WHERE b.workspace_id = scope_id AND b.id = kb_id
                    AND p.embedding_model_id = model_id
                    AND p.embedding_model_revision = model_revision
                    AND p.embedding_dimensions = dimensions;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Active model changed'
                    USING ERRCODE = 'KE409';
            END IF;
            RETURN QUERY
                WITH eligible AS MATERIALIZED (
                    SELECT d.id, c.generation_id, c.indexing_version, c.ordinal,
                        d.filename, d.content_type, c.content, c.embedding
                    FROM knowledge_engine.documents d
                    JOIN knowledge_engine.ingestion_jobs j
                        ON j.workspace_id = d.workspace_id
                        AND j.knowledge_base_id = d.knowledge_base_id
                        AND j.document_id = d.id AND j.id = d.current_generation
                        AND j.kind = 'index' AND j.status = 'succeeded'
                    JOIN knowledge_engine.knowledge_base_indexing_profiles p
                        ON p.workspace_id = j.workspace_id
                        AND p.knowledge_base_id = j.knowledge_base_id
                        AND p.version = j.indexing_version
                        AND p.embedding_model_id = model_id
                        AND p.embedding_model_revision = model_revision
                        AND p.embedding_dimensions = dimensions
                    JOIN knowledge_engine.document_chunks c
                        ON c.workspace_id = j.workspace_id
                        AND c.knowledge_base_id = j.knowledge_base_id
                        AND c.document_id = j.document_id AND c.generation_id = j.id
                        AND c.indexing_version = j.indexing_version
                    WHERE d.workspace_id = scope_id AND d.knowledge_base_id = kb_id
                        AND d.deleted_at IS NULL
                        AND (document_ids IS NULL OR d.id = ANY(document_ids))
                        AND (media_type IS NULL OR d.content_type = media_type)
                        AND (created_from IS NULL OR d.created_at >= created_from)
                        AND (created_before IS NULL OR d.created_at < created_before)
                )
                SELECT e.id, e.generation_id, e.indexing_version, e.ordinal,
                    e.filename, e.content_type, e.content,
                    1 - (e.embedding OPERATOR(public.<=>) query_vector)
                FROM eligible e
                WHERE public.vector_norm(e.embedding) > 0
                ORDER BY e.embedding OPERATOR(public.<=>) query_vector, e.id,
                    e.generation_id, e.ordinal
                LIMIT candidate_limit;
        END
        $body$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {_FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_FUNCTION} TO ke_runtime")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_FUNCTION}")
    op.execute("ALTER TABLE knowledge_engine.knowledge_bases DROP COLUMN ranking_mode")
