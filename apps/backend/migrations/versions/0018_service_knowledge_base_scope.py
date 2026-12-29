"""Let workspace service keys create and configure knowledge bases."""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

_SCOPE = "knowledge_bases:write"
_HELPER = "knowledge_engine.knowledge_base_write_allows(uuid, text)"
_SERVICE_SCOPES = "ARRAY['knowledge_bases:read', 'knowledge_bases:write']"


def _permission_matrix(*, enabled: bool) -> None:
    # Delegation requires the human to hold every scope, so editors and
    # above, who can create and update knowledge bases, also hold this one.
    write = f", '{_SCOPE}'" if enabled else ""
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
                    'retrieval:query', 'documents:read', 'documents:write',
                    'evaluations:read', 'evaluations:write'{write}
                )
                WHEN 'admin' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage', 'service_accounts:manage', 'api_keys:manage',
                    'knowledge_bases:read', 'knowledge_bases:create',
                    'knowledge_bases:update', 'knowledge_bases:delete',
                    'retrieval:query', 'documents:read', 'documents:write',
                    'evaluations:read', 'evaluations:write'{write}
                )
                WHEN 'editor' THEN permission_id IN (
                    'workspace:read', 'members:read', 'knowledge_bases:read',
                    'knowledge_bases:create', 'knowledge_bases:update',
                    'retrieval:query', 'documents:read', 'documents:write',
                    'evaluations:read', 'evaluations:write'{write}
                )
                WHEN 'viewer' THEN permission_id IN (
                    'workspace:read', 'members:read', 'knowledge_bases:read',
                    'retrieval:query', 'documents:read', 'evaluations:read'
                )
                ELSE false
            END,
            false
        );
    """)


def _scope_set(*, enabled: bool) -> None:
    extra = f", '{_SCOPE}'" if enabled else ""
    maximum = 9 if enabled else 8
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
                       'retrieval:query', 'documents:read', 'documents:write',
                       'evaluations:read', 'evaluations:write'{extra}
                   ))
                FROM unnest(scope_set) AS scope
            )),
            false
        );
    """)


def _create_helper() -> None:
    # Humans keep their role permissions. A service key needs both scopes and
    # never deletes: service_write_allows serializes it with key revocation.
    op.execute(f"""
        CREATE FUNCTION knowledge_engine.knowledge_base_write_allows(
            scope_id uuid, required_permission text
        )
        RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF knowledge_engine.workspace_write_role(
                scope_id, NULL, required_permission
            ) IS NOT NULL THEN RETURN true; END IF;
            RETURN required_permission IN (
                'knowledge_bases:create', 'knowledge_bases:update'
            ) AND knowledge_engine.service_write_allows(scope_id, {_SERVICE_SCOPES});
        END;
        $$;
        REVOKE ALL ON FUNCTION {_HELPER} FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION {_HELPER} TO ke_runtime;
    """)


def _check(permission: str, *, enabled: bool) -> str:
    if enabled:
        return (
            "NOT knowledge_engine.knowledge_base_write_allows("
            f"scope_id, '{permission}')"
        )
    return (
        f"knowledge_engine.workspace_write_role(scope_id, NULL, '{permission}') IS NULL"
    )


def _functions(*, enabled: bool) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION knowledge_engine.create_knowledge_base(
            scope_id uuid, kb_name text, kb_description text, top_k integer,
            model_id text, model_revision text, dimensions integer,
            size_in_tokens integer, overlap_in_tokens integer, unit text
        )
        RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE kb_id uuid;
        BEGIN
            IF {_check("knowledge_bases:create", enabled=enabled)}
            THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE = 'KE403'; END IF;
            INSERT INTO knowledge_engine.knowledge_bases (
                workspace_id, name, description, retrieval_top_k
            ) VALUES (scope_id, kb_name, kb_description, top_k) RETURNING id INTO kb_id;
            INSERT INTO knowledge_engine.knowledge_base_indexing_profiles (
                workspace_id, knowledge_base_id, version, embedding_model_id,
                embedding_model_revision, embedding_dimensions,
                chunk_size, chunk_overlap, chunk_unit
            ) VALUES (
                scope_id, kb_id, 1, model_id,
                model_revision, dimensions, size_in_tokens, overlap_in_tokens, unit
            );
            RETURN kb_id;
        END;
        $$;

        CREATE OR REPLACE FUNCTION knowledge_engine.publish_indexing_profile(
            scope_id uuid, kb_id uuid, expected_version integer,
            model_id text, model_revision text, dimensions integer,
            size_in_tokens integer, overlap_in_tokens integer, unit text
        )
        RETURNS integer LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE current_version integer;
        BEGIN
            IF {_check("knowledge_bases:update", enabled=enabled)}
            THEN RAISE EXCEPTION 'Forbidden' USING ERRCODE = 'KE403'; END IF;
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
                chunk_size, chunk_overlap, chunk_unit
            ) VALUES (
                scope_id, kb_id, current_version + 1, model_id,
                model_revision, dimensions, size_in_tokens, overlap_in_tokens, unit
            );
            UPDATE knowledge_engine.knowledge_bases SET current_indexing_version =
                current_version + 1 WHERE workspace_id = scope_id AND id = kb_id;
            RETURN current_version + 1;
        END;
        $$;
    """)


def _update_policy(*, enabled: bool) -> None:
    if enabled:
        using = (
            "knowledge_engine.knowledge_base_write_allows("
            "workspace_id, 'knowledge_bases:update')"
        )
        service = (
            f"OR coalesce({_SERVICE_SCOPES} <@ "
            "knowledge_engine.service_context_scopes(workspace_id), false)"
        )
    else:
        using = (
            "knowledge_engine.workspace_write_role("
            "workspace_id, NULL, 'knowledge_bases:update') IS NOT NULL"
        )
        service = ""
    op.execute(f"""
        ALTER POLICY knowledge_bases_update ON knowledge_engine.knowledge_bases
            USING ({using})
            WITH CHECK (
                knowledge_engine.workspace_permission_allows(
                    knowledge_engine.workspace_role(workspace_id),
                    'knowledge_bases:update'
                ) {service}
            );
    """)


def upgrade() -> None:
    _permission_matrix(enabled=True)
    _scope_set(enabled=True)
    _create_helper()
    _functions(enabled=True)
    _update_policy(enabled=True)


def downgrade() -> None:
    op.execute(f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM knowledge_engine.service_accounts
                WHERE '{_SCOPE}' = ANY (allowed_scopes)
            ) OR EXISTS (
                SELECT FROM knowledge_engine.service_account_keys
                WHERE '{_SCOPE}' = ANY (scopes) AND revoked_at IS NULL
                    AND expires_at > pg_catalog.statement_timestamp()
            ) THEN
                RAISE EXCEPTION 'Remove {_SCOPE} from accounts and live keys';
            END IF;
        END
        $$;
    """)
    _update_policy(enabled=False)
    _functions(enabled=False)
    op.execute(f"DROP FUNCTION {_HELPER}")
    _scope_set(enabled=False)
    _permission_matrix(enabled=False)
