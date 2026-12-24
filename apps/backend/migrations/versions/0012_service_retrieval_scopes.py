"""Let workspace service keys read knowledge bases and run retrieval."""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

_NEW_SCOPES = ("knowledge_bases:read", "retrieval:query")
_KB_TABLES = ("knowledge_bases", "knowledge_base_indexing_profiles")

_HUMAN_KB_READ = """coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(scope_id), 'knowledge_bases:read'
            ), false)"""
_SERVICE_RETRIEVAL = """(knowledge_engine.service_scope_allows(
                scope_id, 'knowledge_bases:read'
            ) AND knowledge_engine.service_scope_allows(
                scope_id, 'retrieval:query'
            ))"""


def _permission_matrix(*, enabled: bool) -> None:
    query = ", 'retrieval:query'" if enabled else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION knowledge_engine.workspace_permission_allows(
            actor_role text, permission_id text
        )
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp
        RETURN coalesce(
            CASE actor_role
                WHEN 'owner' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage', 'ownership:transfer',
                    'service_accounts:manage', 'api_keys:manage',
                    'knowledge_bases:read', 'knowledge_bases:create',
                    'knowledge_bases:update', 'knowledge_bases:delete'{query}
                )
                WHEN 'admin' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage', 'service_accounts:manage', 'api_keys:manage',
                    'knowledge_bases:read', 'knowledge_bases:create',
                    'knowledge_bases:update', 'knowledge_bases:delete'{query}
                )
                WHEN 'editor' THEN permission_id IN (
                    'workspace:read', 'members:read', 'knowledge_bases:read',
                    'knowledge_bases:create', 'knowledge_bases:update'{query}
                )
                WHEN 'viewer' THEN permission_id IN (
                    'workspace:read', 'members:read', 'knowledge_bases:read'{query}
                )
                ELSE false
            END,
            false
        );
    """)


def _scope_set(*, enabled: bool) -> None:
    extra = ", 'knowledge_bases:read', 'retrieval:query'" if enabled else ""
    maximum = 4 if enabled else 2
    op.execute(f"""
        CREATE OR REPLACE FUNCTION knowledge_engine.service_scope_set_valid(
            scope_set text[]
        )
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp
        RETURN coalesce(
            cardinality(scope_set) = 0 OR (
            array_ndims(scope_set) = 1 AND array_lower(scope_set, 1) = 1
            AND cardinality(scope_set) BETWEEN 1 AND {maximum}
            AND (
                SELECT count(DISTINCT scope) = cardinality(scope_set)
                   AND bool_and(scope IN ('workspace:read', 'members:read'{extra}))
                FROM unnest(scope_set) AS scope
            )),
            false
        );
    """)


def _kb_read_policies(*, enabled: bool) -> None:
    service = (
        "OR knowledge_engine.service_scope_allows(workspace_id, 'knowledge_bases:read')"
        if enabled
        else ""
    )
    for table in _KB_TABLES:
        op.execute(f"""
            ALTER POLICY {table}_read ON knowledge_engine.{table} USING (
                knowledge_engine.workspace_permission_allows(
                    knowledge_engine.workspace_role(workspace_id),
                    'knowledge_bases:read'
                ) {service}
            );
        """)


def _search_functions(*, enabled: bool) -> None:
    allowed = (
        f"({_HUMAN_KB_READ} OR {_SERVICE_RETRIEVAL})" if enabled else _HUMAN_KB_READ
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
        SET search_path = pg_catalog, pg_temp
        AS $body$
        BEGIN
            IF NOT {allowed} THEN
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

        CREATE OR REPLACE FUNCTION knowledge_engine.lexical_search(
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
            IF NOT {allowed} THEN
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


def upgrade() -> None:
    _permission_matrix(enabled=True)
    _scope_set(enabled=True)
    _kb_read_policies(enabled=True)
    _search_functions(enabled=True)


def downgrade() -> None:
    scopes = ", ".join(f"'{scope}'" for scope in _NEW_SCOPES)
    op.execute(f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM knowledge_engine.service_accounts
                WHERE allowed_scopes && ARRAY[{scopes}]
            ) OR EXISTS (
                SELECT FROM knowledge_engine.service_account_keys
                WHERE scopes && ARRAY[{scopes}] AND revoked_at IS NULL
                    AND expires_at > pg_catalog.statement_timestamp()
            ) THEN
                RAISE EXCEPTION 'Remove retrieval scopes from accounts and live keys';
            END IF;
        END
        $$;
    """)
    _search_functions(enabled=False)
    _kb_read_policies(enabled=False)
    _scope_set(enabled=False)
    _permission_matrix(enabled=False)
