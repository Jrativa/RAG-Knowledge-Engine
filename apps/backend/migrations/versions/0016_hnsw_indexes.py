"""Approximate dense search with per-dimension HNSW indexes.

The embedding column has no fixed dimension, so each common dimension gets a
partial HNSW index over a fixed-width cast. dense_search uses it for those
dimensions and keeps exact search for every other dimension.
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

# Common open and hosted embedding widths. pgvector indexes up to 2,000.
INDEXED_DIMENSIONS = (384, 768, 1024, 1536)
# Candidate lists hold at most 100 chunks. A list twice that size keeps
# recall high under tenant and metadata filters; see ADR 0019.
EF_SEARCH = 200

_ALLOWED = """(coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(scope_id), 'knowledge_bases:read'
            ), false) OR (knowledge_engine.service_scope_allows(
                scope_id, 'knowledge_bases:read'
            ) AND knowledge_engine.service_scope_allows(
                scope_id, 'retrieval:query'
            )))"""

# The same eligibility as exact search: the current successful generation of a
# visible document, indexed with the requested model, matching the filters.
_APPROXIMATE = """
            WITH nearest AS MATERIALIZED (
                SELECT c.document_id, c.generation_id, c.indexing_version,
                    c.ordinal, c.content,
                    (c.embedding::public.vector(%1$s))
                        OPERATOR(public.<=>) ($1::public.vector(%1$s)) AS distance
                FROM knowledge_engine.document_chunks c
                WHERE c.embedding_dimensions = %1$s
                    AND c.workspace_id = $2 AND c.knowledge_base_id = $3
                    AND public.vector_norm(c.embedding) > 0
                    AND EXISTS (
                        SELECT FROM knowledge_engine.documents d
                        JOIN knowledge_engine.ingestion_jobs j
                            ON j.workspace_id = d.workspace_id
                            AND j.knowledge_base_id = d.knowledge_base_id
                            AND j.document_id = d.id AND j.id = d.current_generation
                            AND j.kind = 'index' AND j.status = 'succeeded'
                        JOIN knowledge_engine.knowledge_base_indexing_profiles p
                            ON p.workspace_id = j.workspace_id
                            AND p.knowledge_base_id = j.knowledge_base_id
                            AND p.version = j.indexing_version
                            AND p.embedding_model_id = $4
                            AND p.embedding_model_revision = $5
                            AND p.embedding_dimensions = %1$s
                        WHERE d.workspace_id = c.workspace_id
                            AND d.knowledge_base_id = c.knowledge_base_id
                            AND d.id = c.document_id
                            AND j.id = c.generation_id
                            AND j.indexing_version = c.indexing_version
                            AND d.deleted_at IS NULL
                            AND ($6::uuid[] IS NULL OR d.id = ANY($6::uuid[]))
                            AND ($7::text IS NULL OR d.content_type = $7::text)
                            AND ($8::timestamptz IS NULL
                                OR d.created_at >= $8::timestamptz)
                            AND ($9::timestamptz IS NULL
                                OR d.created_at < $9::timestamptz)
                        -- Keep this a per-row filter on the ordered index scan
                        -- instead of a semi-join that would sort every chunk.
                        OFFSET 0
                    )
                ORDER BY distance
                LIMIT $10
            )
            SELECT n.document_id, n.generation_id, n.indexing_version, n.ordinal,
                d.filename, d.content_type, n.content, 1 - n.distance
            FROM nearest n
            JOIN knowledge_engine.documents d
                ON d.workspace_id = $2 AND d.knowledge_base_id = $3
                AND d.id = n.document_id
            ORDER BY n.distance, n.document_id, n.generation_id, n.ordinal
"""

_EXACT = """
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
                LIMIT candidate_limit;"""


def _dense_search(*, approximate: bool) -> None:
    dimensions = ", ".join(str(width) for width in INDEXED_DIMENSIONS)
    # The search list and iterative scan apply only while this function runs.
    settings = (
        f"\n        SET hnsw.ef_search = {EF_SEARCH}"
        "\n        SET hnsw.iterative_scan = 'relaxed_order'"
        if approximate
        else ""
    )
    search = (
        f"""
            IF dimensions IN ({dimensions}) THEN
                -- A literal width lets the planner match the partial index.
                RETURN QUERY EXECUTE format($query${_APPROXIMATE}$query$, dimensions)
                USING query_vector, scope_id, kb_id, model_id, model_revision,
                    document_ids, media_type, created_from, created_before,
                    candidate_limit;
                RETURN;
            END IF;{_EXACT}"""
        if approximate
        else _EXACT
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION knowledge_engine.dense_search(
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
        SET search_path = pg_catalog, pg_temp{settings}
        AS $body$
        BEGIN
            IF NOT {_ALLOWED} THEN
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
            END IF;{search}
        END
        $body$;
    """)


def upgrade() -> None:
    for width in INDEXED_DIMENSIONS:
        op.execute(f"""
            -- An operator may build it CONCURRENTLY beforehand; see ADR 0019.
            CREATE INDEX IF NOT EXISTS document_chunks_embedding_hnsw_{width}
                ON knowledge_engine.document_chunks
                USING hnsw (
                    (embedding::public.vector({width})) public.vector_cosine_ops
                )
                WHERE embedding_dimensions = {width};
        """)
    _dense_search(approximate=True)


def downgrade() -> None:
    # CREATE OR REPLACE also replaces the function's SET clauses.
    _dense_search(approximate=False)
    for width in INDEXED_DIMENSIONS:
        op.execute(
            f"DROP INDEX knowledge_engine.document_chunks_embedding_hnsw_{width}"
        )
