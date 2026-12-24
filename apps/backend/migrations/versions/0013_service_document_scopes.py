"""Let workspace service keys read and ingest documents."""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_NEW_SCOPES = ("documents:read", "documents:write")


def _permission_matrix(*, enabled: bool) -> None:
    read = ", 'documents:read'" if enabled else ""
    write = ", 'documents:read', 'documents:write'" if enabled else ""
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
                    'retrieval:query'{write}
                )
                WHEN 'admin' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage', 'service_accounts:manage', 'api_keys:manage',
                    'knowledge_bases:read', 'knowledge_bases:create',
                    'knowledge_bases:update', 'knowledge_bases:delete',
                    'retrieval:query'{write}
                )
                WHEN 'editor' THEN permission_id IN (
                    'workspace:read', 'members:read', 'knowledge_bases:read',
                    'knowledge_bases:create', 'knowledge_bases:update',
                    'retrieval:query'{write}
                )
                WHEN 'viewer' THEN permission_id IN (
                    'workspace:read', 'members:read', 'knowledge_bases:read',
                    'retrieval:query'{read}
                )
                ELSE false
            END,
            false
        );
    """)


def _scope_set(*, enabled: bool) -> None:
    extra = ", 'documents:read', 'documents:write'" if enabled else ""
    maximum = 6 if enabled else 4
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
                       'retrieval:query'{extra}
                   ))
                FROM unnest(scope_set) AS scope
            )),
            false
        );
    """)


def _read_policies(*, enabled: bool) -> None:
    service = (
        "OR (knowledge_engine.service_scope_allows(workspace_id, 'documents:read') "
        "AND knowledge_engine.service_scope_allows("
        "workspace_id, 'knowledge_bases:read'))"
        if enabled
        else ""
    )
    op.execute(f"""
        ALTER POLICY documents_read ON knowledge_engine.documents USING (
            state <> 'staging' AND deleted_at IS NULL
            AND (knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(workspace_id), 'knowledge_bases:read'
            ) {service})
        );
        ALTER POLICY ingestion_jobs_read ON knowledge_engine.ingestion_jobs USING (
            (knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(workspace_id), 'knowledge_bases:read'
            ) {service}) AND EXISTS (
                SELECT FROM knowledge_engine.documents d
                WHERE d.workspace_id = ingestion_jobs.workspace_id
                    AND d.knowledge_base_id = ingestion_jobs.knowledge_base_id
                    AND d.id = ingestion_jobs.document_id
            )
        );
    """)


def _service_write_branch() -> str:
    """Authorize a service key and serialize it with workspace and key changes."""
    return """
            IF knowledge_engine.service_scope_allows(w, 'documents:write')
                AND knowledge_engine.service_scope_allows(w, 'knowledge_bases:read')
            THEN
                PERFORM FROM knowledge_engine.workspaces
                    WHERE id = w AND status = 'active' FOR NO KEY UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION USING ERRCODE = 'KE404',
                        MESSAGE = 'Resource not found';
                END IF;
                -- Account updates and key issuance or revocation lock this row.
                PERFORM FROM knowledge_engine.service_accounts sa
                    WHERE sa.workspace_id = w
                        AND sa.id = knowledge_engine._workspace_context_uuid(
                            'ke.service_account_id')
                    FOR SHARE;
                IF NOT (knowledge_engine.service_scope_allows(w, 'documents:write')
                    AND knowledge_engine.service_scope_allows(
                        w, 'knowledge_bases:read'))
                THEN
                    RAISE EXCEPTION USING ERRCODE = 'KE403', MESSAGE = 'Forbidden';
                END IF;
                SELECT current_indexing_version INTO v
                    FROM knowledge_engine.knowledge_bases
                    WHERE workspace_id = w AND id = k;
                IF NOT FOUND THEN
                    RAISE EXCEPTION USING ERRCODE = 'KE404',
                        MESSAGE = 'Resource not found';
                END IF;
                RETURN v;
            END IF;
    """


def _require_write(*, enabled: bool) -> None:
    service = _service_write_branch() if enabled else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION knowledge_engine.ingestion_require_write(
            w uuid, k uuid
        ) RETURNS integer
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $body$
        DECLARE v integer;
        BEGIN
            {service}
            IF NOT coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(w), 'knowledge_bases:read'), false) THEN
                RAISE EXCEPTION USING ERRCODE = 'KE404', MESSAGE = 'Resource not found';
            END IF;
            SELECT current_indexing_version INTO v FROM knowledge_engine.knowledge_bases
                WHERE workspace_id = w AND id = k;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'KE404', MESSAGE = 'Resource not found';
            END IF;
            IF NOT coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_write_role(
                    w, NULL, 'knowledge_bases:update'
                ), 'knowledge_bases:update'), false) THEN
                RAISE EXCEPTION USING ERRCODE = 'KE403', MESSAGE = 'Forbidden';
            END IF;
            SELECT current_indexing_version INTO v FROM knowledge_engine.knowledge_bases
                WHERE workspace_id = w AND id = k;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'KE404', MESSAGE = 'Resource not found';
            END IF;
            RETURN v;
        END;
        $body$;
    """)


def upgrade() -> None:
    _permission_matrix(enabled=True)
    _scope_set(enabled=True)
    _read_policies(enabled=True)
    _require_write(enabled=True)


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
                RAISE EXCEPTION 'Remove document scopes from accounts and live keys';
            END IF;
        END
        $$;
    """)
    _require_write(enabled=False)
    _read_policies(enabled=False)
    _scope_set(enabled=False)
    _permission_matrix(enabled=False)
