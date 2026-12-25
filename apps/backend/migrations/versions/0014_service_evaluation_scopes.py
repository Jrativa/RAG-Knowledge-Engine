"""Let workspace service keys read and run evaluations."""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

_NEW_SCOPES = ("evaluations:read", "evaluations:write")
_TABLES = ("evaluation_datasets", "evaluation_dataset_versions", "evaluation_reports")
_WRITE_SCOPES = (
    "ARRAY['knowledge_bases:read', 'retrieval:query', "
    "'evaluations:read', 'evaluations:write']"
)
_HELPER = "knowledge_engine.service_write_allows(uuid, text[])"


def _service_reads(column: str) -> str:
    return (
        f"(knowledge_engine.service_scope_allows({column}, 'evaluations:read') "
        f"AND knowledge_engine.service_scope_allows({column}, 'knowledge_bases:read'))"
    )


def _service_holds_write(column: str) -> str:
    return (
        f"coalesce({_WRITE_SCOPES} <@ "
        f"knowledge_engine.service_context_scopes({column}), false)"
    )


def _permission_matrix(*, enabled: bool) -> None:
    read = ", 'evaluations:read'" if enabled else ""
    write = ", 'evaluations:read', 'evaluations:write'" if enabled else ""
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
                    'knowledge_bases:update', 'knowledge_bases:delete',
                    'retrieval:query', 'documents:read', 'documents:write'{write}
                )
                WHEN 'admin' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage', 'service_accounts:manage', 'api_keys:manage',
                    'knowledge_bases:read', 'knowledge_bases:create',
                    'knowledge_bases:update', 'knowledge_bases:delete',
                    'retrieval:query', 'documents:read', 'documents:write'{write}
                )
                WHEN 'editor' THEN permission_id IN (
                    'workspace:read', 'members:read', 'knowledge_bases:read',
                    'knowledge_bases:create', 'knowledge_bases:update',
                    'retrieval:query', 'documents:read', 'documents:write'{write}
                )
                WHEN 'viewer' THEN permission_id IN (
                    'workspace:read', 'members:read', 'knowledge_bases:read',
                    'retrieval:query', 'documents:read'{read}
                )
                ELSE false
            END,
            false
        );
    """)


def _scope_set(*, enabled: bool) -> None:
    extra = ", 'evaluations:read', 'evaluations:write'" if enabled else ""
    maximum = 8 if enabled else 6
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
                   AND bool_and(scope IN (
                       'workspace:read', 'members:read', 'knowledge_bases:read',
                       'retrieval:query', 'documents:read', 'documents:write'{extra}
                   ))
                FROM unnest(scope_set) AS scope
            )),
            false
        );
    """)


def _create_helper() -> None:
    op.execute(f"""
        CREATE FUNCTION knowledge_engine.service_write_allows(
            scope_id uuid, required_scopes text[]
        )
        RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF NOT coalesce(required_scopes <@
                knowledge_engine.service_context_scopes(scope_id), false)
            THEN RETURN false; END IF;
            PERFORM FROM knowledge_engine.workspaces
                WHERE id = scope_id AND status = 'active' FOR NO KEY UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            -- Account updates and key issuance or revocation lock this row.
            PERFORM FROM knowledge_engine.service_accounts a
                WHERE a.workspace_id = scope_id
                    AND a.id = knowledge_engine._workspace_context_uuid(
                        'ke.service_account_id')
                FOR SHARE;
            RETURN coalesce(required_scopes <@
                knowledge_engine.service_context_scopes(scope_id), false);
        END;
        $$;
        REVOKE ALL ON FUNCTION {_HELPER} FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION {_HELPER} TO ke_runtime;
    """)


def _policies(*, enabled: bool) -> None:
    for table in _TABLES:
        read = f"OR {_service_reads('workspace_id')}" if enabled else ""
        write = (
            f"OR knowledge_engine.service_write_allows(workspace_id, {_WRITE_SCOPES})"
            if enabled
            else ""
        )
        op.execute(f"""
            ALTER POLICY {table}_read ON knowledge_engine.{table} USING (
                knowledge_engine.workspace_permission_allows(
                    knowledge_engine.workspace_role(workspace_id),
                    'knowledge_bases:read'
                ) {read}
            );
            ALTER POLICY {table}_insert ON knowledge_engine.{table} WITH CHECK (
                knowledge_engine.workspace_write_role(
                    workspace_id, NULL, 'knowledge_bases:update'
                ) IS NOT NULL {write}
            );
        """)


def _readers(*, enabled: bool) -> None:
    corpus_read = f"OR {_service_reads('scope_id')}" if enabled else ""
    corpus_lock = (
        f"AND NOT knowledge_engine.service_write_allows(scope_id, {_WRITE_SCOPES})"
        if enabled
        else ""
    )
    context = f"OR {_service_holds_write('scope_id')}" if enabled else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION knowledge_engine.evaluation_corpus(
            scope_id uuid, kb_id uuid, docs uuid[], lock_corpus boolean
        )
        RETURNS TABLE (document_id uuid, generation_id uuid, indexing_version integer)
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF NOT (coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(scope_id), 'knowledge_bases:read'
            ), false) {corpus_read}) OR NOT EXISTS (
                SELECT FROM knowledge_engine.knowledge_bases b
                WHERE b.workspace_id = scope_id AND b.id = kb_id
            ) THEN
                RAISE EXCEPTION 'Resource not found' USING ERRCODE = 'KE404';
            END IF;
            IF docs IS NULL OR cardinality(docs) NOT BETWEEN 1 AND 100 THEN
                RAISE EXCEPTION 'Invalid corpus' USING ERRCODE = '22023';
            END IF;
            IF lock_corpus THEN
                IF knowledge_engine.workspace_write_role(
                    scope_id, NULL, 'knowledge_bases:update'
                ) IS NULL {corpus_lock} THEN
                    RAISE EXCEPTION 'Insufficient permissions' USING ERRCODE = 'KE403';
                END IF;
                PERFORM d.id FROM knowledge_engine.documents d
                    WHERE d.workspace_id = scope_id AND d.knowledge_base_id = kb_id
                    AND d.id = ANY(docs) ORDER BY d.id FOR SHARE;
            END IF;
            RETURN QUERY
                SELECT d.id, j.id, j.indexing_version
                FROM knowledge_engine.documents d
                JOIN knowledge_engine.ingestion_jobs j
                    ON j.workspace_id = d.workspace_id
                    AND j.knowledge_base_id = d.knowledge_base_id
                    AND j.document_id = d.id AND j.id = d.current_generation
                    AND j.kind = 'index' AND j.status = 'succeeded'
                WHERE d.workspace_id = scope_id AND d.knowledge_base_id = kb_id
                    AND d.id = ANY(docs) AND d.deleted_at IS NULL
                ORDER BY d.id;
        END;
        $$;

        CREATE OR REPLACE FUNCTION knowledge_engine.evaluation_context(
            scope_id uuid, kb_id uuid, docs uuid[]
        )
        RETURNS TABLE (
            document_id uuid, generation_id uuid, indexing_version integer,
            ordinal integer, filename text, content_type text, content text
        )
        LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF NOT (coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(scope_id), 'knowledge_bases:update'
            ), false) {context}) OR NOT EXISTS (
                SELECT FROM knowledge_engine.knowledge_bases b
                WHERE b.workspace_id = scope_id AND b.id = kb_id
            ) THEN
                RAISE EXCEPTION 'Resource not found' USING ERRCODE = 'KE404';
            END IF;
            IF docs IS NULL OR cardinality(docs) NOT BETWEEN 1 AND 100 THEN
                RAISE EXCEPTION 'Invalid corpus' USING ERRCODE = '22023';
            END IF;
            RETURN QUERY
                SELECT d.id, c.generation_id, c.indexing_version,
                    c.ordinal, d.filename, d.content_type, left(c.content, 12001)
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
                    AND c.document_id = ANY(docs) AND d.deleted_at IS NULL
                ORDER BY d.id, c.ordinal LIMIT 9;
        END;
        $$;
    """)


def upgrade() -> None:
    _permission_matrix(enabled=True)
    _scope_set(enabled=True)
    _create_helper()
    _policies(enabled=True)
    _readers(enabled=True)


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
                RAISE EXCEPTION 'Remove evaluation scopes from accounts and live keys';
            END IF;
        END
        $$;
    """)
    _readers(enabled=False)
    _policies(enabled=False)
    op.execute(f"DROP FUNCTION {_HELPER}")
    _scope_set(enabled=False)
    _permission_matrix(enabled=False)
