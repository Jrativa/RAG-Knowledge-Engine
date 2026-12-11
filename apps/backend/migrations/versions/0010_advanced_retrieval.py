"""Add workspace-scoped full-text search and retrieval strategy settings."""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

_FUNCTION = (
    "knowledge_engine.lexical_search("
    "uuid, uuid, text, uuid[], text, timestamptz, timestamptz, integer)"
)


def upgrade() -> None:
    op.execute("""
        ALTER TABLE knowledge_engine.knowledge_bases
            ADD COLUMN retrieval_strategy text NOT NULL DEFAULT 'dense'
                CHECK (retrieval_strategy IN ('dense', 'lexical', 'hybrid')),
            ADD COLUMN query_rewrite text NOT NULL DEFAULT 'none'
                CHECK (query_rewrite IN ('none', 'ollama'));
        GRANT UPDATE (retrieval_strategy, query_rewrite)
            ON knowledge_engine.knowledge_bases TO ke_runtime;

        CREATE INDEX document_chunks_lexical_idx ON knowledge_engine.document_chunks
            USING gin (to_tsvector('pg_catalog.simple'::regconfig, content));

        CREATE FUNCTION knowledge_engine.lexical_search(
            scope_id uuid, kb_id uuid, query_text text, document_ids uuid[],
            media_type text, created_from timestamptz, created_before timestamptz,
            candidate_limit integer
        )
        RETURNS TABLE (
            document_id uuid, generation_id uuid, indexing_version integer,
            ordinal integer, filename text, content_type text, content text,
            lexical_score double precision
        )
        LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $body$
        DECLARE
            terms tsquery;
        BEGIN
            IF NOT coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(scope_id), 'knowledge_bases:read'
            ), false) THEN
                RAISE EXCEPTION 'Resource not found' USING ERRCODE = 'KE404';
            END IF;
            PERFORM FROM knowledge_engine.knowledge_bases b
                WHERE b.workspace_id = scope_id AND b.id = kb_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Resource not found' USING ERRCODE = 'KE404';
            END IF;
            IF candidate_limit IS NULL OR candidate_limit NOT BETWEEN 1 AND 100
                OR cardinality(document_ids) > 100
                OR query_text IS NULL OR char_length(query_text) NOT BETWEEN 1 AND 1000
                OR octet_length(query_text) > 4000 THEN
                RAISE EXCEPTION 'Invalid search input' USING ERRCODE = '22023';
            END IF;
            terms := plainto_tsquery('pg_catalog.simple'::regconfig, query_text);
            IF numnode(terms) = 0 THEN
                RETURN;
            END IF;
            RETURN QUERY
                SELECT d.id, c.generation_id, c.indexing_version, c.ordinal,
                    d.filename, d.content_type, c.content,
                    ts_rank_cd(
                        to_tsvector('pg_catalog.simple'::regconfig, c.content), terms
                    )::double precision
                FROM knowledge_engine.document_chunks c
                JOIN knowledge_engine.documents d
                    ON d.workspace_id = c.workspace_id
                    AND d.knowledge_base_id = c.knowledge_base_id
                    AND d.id = c.document_id AND d.current_generation = c.generation_id
                JOIN knowledge_engine.ingestion_jobs j
                    ON j.workspace_id = c.workspace_id
                    AND j.knowledge_base_id = c.knowledge_base_id
                    AND j.document_id = c.document_id AND j.id = c.generation_id
                    AND j.indexing_version = c.indexing_version
                    AND j.kind = 'index' AND j.status = 'succeeded'
                WHERE c.workspace_id = scope_id AND c.knowledge_base_id = kb_id
                    AND d.deleted_at IS NULL
                    AND (document_ids IS NULL OR d.id = ANY(document_ids))
                    AND (media_type IS NULL OR d.content_type = media_type)
                    AND (created_from IS NULL OR d.created_at >= created_from)
                    AND (created_before IS NULL OR d.created_at < created_before)
                    AND to_tsvector('pg_catalog.simple'::regconfig, c.content) @@ terms
                ORDER BY 8 DESC, d.id, c.generation_id, c.ordinal
                LIMIT candidate_limit;
        END
        $body$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {_FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_FUNCTION} TO ke_runtime")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_FUNCTION}")
    op.execute("DROP INDEX knowledge_engine.document_chunks_lexical_idx")
    op.execute("""
        ALTER TABLE knowledge_engine.knowledge_bases
            DROP COLUMN retrieval_strategy, DROP COLUMN query_rewrite
    """)
