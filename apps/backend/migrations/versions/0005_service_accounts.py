"""Add workspace service accounts and expiring, revocable API keys."""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

_RUNTIME_FUNCTIONS = (
    "service_scope_set_valid(text[])",
    "service_scopes_delegable(text, text[])",
    "service_key_write_allowed(uuid, uuid, text[], boolean)",
    "service_key_candidate(uuid)",
    "service_context_scopes(uuid)",
    "service_scope_allows(uuid, text)",
)


def _replace_workspace_helpers(*, service_accounts: bool) -> None:
    new_permissions = (
        ", 'service_accounts:manage', 'api_keys:manage'" if service_accounts else ""
    )
    reject_mixed_actor = (
        """
            WHEN setting_name = 'ke.actor_id' AND (
                nullif(pg_catalog.current_setting('ke.service_account_id', true), '')
                    IS NOT NULL
                OR nullif(pg_catalog.current_setting('ke.service_key_id', true), '')
                    IS NOT NULL
            ) THEN NULL
        """
        if service_accounts
        else ""
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION knowledge_engine.workspace_permission_allows(
            actor_role text, permission_id text
        )
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp
        RETURN coalesce(
            CASE actor_role
                WHEN 'owner' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage', 'ownership:transfer'{new_permissions}
                )
                WHEN 'admin' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage'{new_permissions}
                )
                WHEN 'editor' THEN permission_id IN ('workspace:read', 'members:read')
                WHEN 'viewer' THEN permission_id IN ('workspace:read', 'members:read')
                ELSE false
            END,
            false
        );

        CREATE OR REPLACE FUNCTION knowledge_engine._workspace_context_uuid(
            setting_name text
        )
        RETURNS uuid LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp
        RETURN CASE
            {reject_mixed_actor}
            WHEN pg_catalog.pg_input_is_valid(
                pg_catalog.current_setting(setting_name, true), 'uuid'
            ) THEN pg_catalog.current_setting(setting_name, true)::uuid
        END;

        CREATE OR REPLACE FUNCTION knowledge_engine.workspace_write_role(
            scope_id uuid, target_id uuid, required_permission text
        )
        RETURNS text LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE
            actor_id uuid := knowledge_engine._workspace_context_uuid('ke.actor_id');
            actor_role text := knowledge_engine.workspace_role(scope_id);
            locked_users integer;
            required_users integer := CASE
                WHEN target_id IS NULL OR target_id = actor_id THEN 1 ELSE 2 END;
        BEGIN
            IF (required_permission IN (
                'workspace:update', 'members:manage',
                'ownership:transfer'{new_permissions}
            )) IS NOT TRUE OR NOT knowledge_engine.workspace_permission_allows(
                actor_role, required_permission
            ) THEN RETURN NULL; END IF;

            PERFORM w.id FROM knowledge_engine.workspaces AS w
            WHERE w.id = scope_id AND w.status = 'active' FOR NO KEY UPDATE;
            IF NOT FOUND THEN RETURN NULL; END IF;

            PERFORM u.id FROM knowledge_engine.users AS u
            WHERE u.id IN (actor_id, target_id) AND u.status = 'active'
            ORDER BY u.id FOR SHARE;
            GET DIAGNOSTICS locked_users = ROW_COUNT;
            IF locked_users <> required_users THEN RETURN NULL; END IF;

            actor_role := knowledge_engine.workspace_role(scope_id);
            IF NOT knowledge_engine.workspace_permission_allows(
                actor_role, required_permission
            ) THEN RETURN NULL; END IF;
            RETURN actor_role;
        END;
        $$;
        """
    )


def _replace_read_policies(*, service_accounts: bool) -> None:
    scope_workspace = (
        "OR knowledge_engine.service_scope_allows(id, 'workspace:read')"
        if service_accounts
        else ""
    )
    scope_members = (
        "OR knowledge_engine.service_scope_allows(workspace_id, 'members:read')"
        if service_accounts
        else ""
    )
    op.execute(
        f"""
        ALTER POLICY workspace_read ON knowledge_engine.workspaces USING (
            knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(id), 'workspace:read'
            ) {scope_workspace}
        );
        ALTER POLICY membership_read ON knowledge_engine.workspace_memberships USING (
            knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(workspace_id), 'members:read'
            ) {scope_members}
        );
        """
    )


def upgrade() -> None:
    _replace_workspace_helpers(service_accounts=True)
    op.execute(
        """
        CREATE FUNCTION knowledge_engine.service_scope_set_valid(scope_set text[])
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp
        RETURN coalesce(
            cardinality(scope_set) = 0 OR (
            array_ndims(scope_set) = 1 AND array_lower(scope_set, 1) = 1
            AND cardinality(scope_set) BETWEEN 1 AND 2
            AND (
                SELECT count(DISTINCT scope) = cardinality(scope_set)
                   AND bool_and(scope IN ('workspace:read', 'members:read'))
                FROM unnest(scope_set) AS scope
            )),
            false
        );

        CREATE FUNCTION knowledge_engine.service_scopes_delegable(
            actor_role text, scope_set text[]
        )
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp
        RETURN knowledge_engine.service_scope_set_valid(scope_set)
            AND (
                knowledge_engine.workspace_permission_allows(
                    actor_role, 'service_accounts:manage'
                ) OR knowledge_engine.workspace_permission_allows(
                    actor_role, 'api_keys:manage'
                )
            )
            AND NOT EXISTS (
                SELECT FROM unnest(scope_set) AS scope
                WHERE NOT knowledge_engine.workspace_permission_allows(
                    actor_role, scope
                )
            );

        CREATE TABLE knowledge_engine.service_accounts (
            id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
            workspace_id uuid NOT NULL REFERENCES knowledge_engine.workspaces (id),
            created_by uuid NOT NULL REFERENCES knowledge_engine.users (id)
                DEFAULT nullif(
                    pg_catalog.current_setting('ke.actor_id', true), ''
                )::uuid,
            name text NOT NULL CHECK (length(name) <= 120 AND name ~ '[^[:space:]]'),
            description text CHECK (length(description) <= 1000),
            status text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'suspended')),
            allowed_scopes text[] NOT NULL
                CHECK (knowledge_engine.service_scope_set_valid(allowed_scopes)),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.statement_timestamp(),
            updated_at timestamptz NOT NULL DEFAULT pg_catalog.statement_timestamp(),
            UNIQUE (workspace_id, id)
        );

        CREATE TABLE knowledge_engine.service_account_keys (
            id uuid PRIMARY KEY,
            workspace_id uuid NOT NULL,
            service_account_id uuid NOT NULL,
            created_by uuid NOT NULL REFERENCES knowledge_engine.users (id)
                DEFAULT nullif(
                    pg_catalog.current_setting('ke.actor_id', true), ''
                )::uuid,
            scopes text[] NOT NULL CHECK (
                cardinality(scopes) > 0
                    AND knowledge_engine.service_scope_set_valid(scopes)
            ),
            digest bytea NOT NULL CHECK (octet_length(digest) = 32),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.statement_timestamp(),
            expires_at timestamptz NOT NULL,
            revoked_at timestamptz,
            FOREIGN KEY (workspace_id, service_account_id)
                REFERENCES knowledge_engine.service_accounts (workspace_id, id),
            CHECK (expires_at > created_at
                AND expires_at <= created_at + interval '2160 hours')
        );
        CREATE INDEX service_keys_account_idx ON knowledge_engine.service_account_keys
            (workspace_id, service_account_id, id);

        CREATE FUNCTION knowledge_engine._guard_service_record()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
                OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
                OR NEW.created_at IS DISTINCT FROM OLD.created_at
                OR NEW.created_by IS DISTINCT FROM OLD.created_by
            THEN
                RAISE EXCEPTION 'Immutable service identity' USING ERRCODE = '23514';
            END IF;
            IF TG_TABLE_NAME = 'service_accounts' THEN
                NEW.updated_at := pg_catalog.statement_timestamp();
            ELSE
                IF NEW.service_account_id IS DISTINCT FROM OLD.service_account_id
                    OR NEW.scopes IS DISTINCT FROM OLD.scopes
                    OR NEW.digest IS DISTINCT FROM OLD.digest
                    OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
                    OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at
                        IS DISTINCT FROM OLD.revoked_at)
                THEN
                    RAISE EXCEPTION 'Immutable service key' USING ERRCODE = '23514';
                END IF;
                IF OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL THEN
                    NEW.revoked_at := pg_catalog.statement_timestamp();
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        REVOKE ALL ON FUNCTION knowledge_engine._guard_service_record() FROM PUBLIC;
        CREATE TRIGGER service_account_guard
            BEFORE UPDATE ON knowledge_engine.service_accounts
            FOR EACH ROW EXECUTE FUNCTION knowledge_engine._guard_service_record();
        CREATE TRIGGER service_key_guard
            BEFORE UPDATE ON knowledge_engine.service_account_keys
            FOR EACH ROW EXECUTE FUNCTION knowledge_engine._guard_service_record();
        """
    )
    op.execute(
        """
        CREATE FUNCTION knowledge_engine.service_key_write_allowed(
            scope_id uuid, account_id uuid, requested_scopes text[], issuing boolean
        )
        RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE
            actor_role text;
            account_status text;
            account_scopes text[];
        BEGIN
            actor_role := knowledge_engine.workspace_write_role(
                scope_id, NULL, 'api_keys:manage'
            );
            IF NOT knowledge_engine.service_scopes_delegable(
                actor_role, requested_scopes
            ) THEN RETURN false; END IF;

            SELECT a.status, a.allowed_scopes INTO account_status, account_scopes
            FROM knowledge_engine.service_accounts AS a
            WHERE a.workspace_id = scope_id AND a.id = account_id
            FOR NO KEY UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            RETURN NOT issuing
                OR (account_status = 'active' AND cardinality(requested_scopes) > 0
                    AND requested_scopes <@ account_scopes);
        END;
        $$;

        CREATE FUNCTION knowledge_engine.service_key_candidate(public_id uuid)
        RETURNS TABLE (
            digest bytea, account_id uuid, workspace_id uuid, scopes text[]
        )
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $$
            SELECT k.digest, a.id, a.workspace_id, ARRAY (
                SELECT scope FROM unnest(k.scopes) AS scope
                WHERE scope = ANY (a.allowed_scopes)
                ORDER BY scope
            )
            FROM knowledge_engine.service_account_keys AS k
            JOIN knowledge_engine.service_accounts AS a
                ON a.workspace_id = k.workspace_id AND a.id = k.service_account_id
            JOIN knowledge_engine.workspaces AS w ON w.id = a.workspace_id
            WHERE k.id = public_id AND k.revoked_at IS NULL
                AND k.expires_at > pg_catalog.statement_timestamp()
                AND a.status = 'active' AND w.status = 'active'
        $$;

        CREATE FUNCTION knowledge_engine.service_context_scopes(scope_id uuid)
        RETURNS text[] LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        RETURN (
            SELECT c.scopes FROM knowledge_engine.service_key_candidate(
                knowledge_engine._workspace_context_uuid('ke.service_key_id')
            ) AS c
            WHERE nullif(pg_catalog.current_setting('ke.actor_id', true), '') IS NULL
                AND c.account_id =
                    knowledge_engine._workspace_context_uuid('ke.service_account_id')
                AND c.workspace_id = scope_id
                AND scope_id =
                    knowledge_engine._workspace_context_uuid('ke.workspace_id')
        );

        CREATE FUNCTION knowledge_engine.service_scope_allows(
            scope_id uuid, required_scope text
        )
        RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp
        RETURN coalesce(required_scope = ANY (
            knowledge_engine.service_context_scopes(scope_id)
        ), false);
        """
    )
    for signature in _RUNTIME_FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION knowledge_engine.{signature} FROM PUBLIC")
        op.execute(
            f"GRANT EXECUTE ON FUNCTION knowledge_engine.{signature} TO ke_runtime"
        )

    op.execute(
        """
        REVOKE ALL ON knowledge_engine.service_accounts,
            knowledge_engine.service_account_keys FROM PUBLIC, ke_runtime;
        GRANT SELECT ON knowledge_engine.service_accounts TO ke_runtime;
        GRANT INSERT (workspace_id, name, description, allowed_scopes),
            UPDATE (name, description, status, allowed_scopes)
            ON knowledge_engine.service_accounts TO ke_runtime;
        GRANT SELECT (
            id, workspace_id, service_account_id, created_by, scopes,
            created_at, expires_at, revoked_at
        ) ON knowledge_engine.service_account_keys TO ke_runtime;
        GRANT INSERT (id, workspace_id, service_account_id, scopes, digest, expires_at),
            UPDATE (revoked_at) ON knowledge_engine.service_account_keys TO ke_runtime;

        ALTER TABLE knowledge_engine.service_accounts ENABLE ROW LEVEL SECURITY;
        ALTER TABLE knowledge_engine.service_accounts FORCE ROW LEVEL SECURITY;
        ALTER TABLE knowledge_engine.service_account_keys ENABLE ROW LEVEL SECURITY;
        ALTER TABLE knowledge_engine.service_account_keys FORCE ROW LEVEL SECURITY;

        CREATE POLICY service_account_migrate_read ON knowledge_engine.service_accounts
            FOR SELECT TO ke_migrate USING (true);
        CREATE POLICY service_account_migrate_add ON knowledge_engine.service_accounts
            FOR INSERT TO ke_migrate WITH CHECK (true);
        CREATE POLICY service_account_migrate_update
            ON knowledge_engine.service_accounts
            FOR UPDATE TO ke_migrate USING (true) WITH CHECK (true);
        CREATE POLICY service_key_migrate_read ON knowledge_engine.service_account_keys
            FOR SELECT TO ke_migrate USING (true);
        CREATE POLICY service_key_migrate_add ON knowledge_engine.service_account_keys
            FOR INSERT TO ke_migrate WITH CHECK (true);

        CREATE POLICY service_account_read ON knowledge_engine.service_accounts
            FOR SELECT TO ke_runtime USING (
                knowledge_engine.workspace_permission_allows(
                    knowledge_engine.workspace_role(workspace_id),
                    'service_accounts:manage'
                )
            );
        CREATE POLICY service_account_create ON knowledge_engine.service_accounts
            FOR INSERT TO ke_runtime WITH CHECK (
                knowledge_engine.service_scopes_delegable(
                    knowledge_engine.workspace_write_role(
                        workspace_id, NULL, 'service_accounts:manage'
                    ), allowed_scopes
                )
            );
        CREATE POLICY service_account_update ON knowledge_engine.service_accounts
            FOR UPDATE TO ke_runtime USING (
                knowledge_engine.service_scopes_delegable(
                    knowledge_engine.workspace_write_role(
                        workspace_id, NULL, 'service_accounts:manage'
                    ), allowed_scopes
                )
            ) WITH CHECK (
                knowledge_engine.service_scopes_delegable(
                    knowledge_engine.workspace_role(workspace_id), allowed_scopes
                )
            );
        CREATE POLICY service_key_read ON knowledge_engine.service_account_keys
            FOR SELECT TO ke_runtime USING (
                knowledge_engine.workspace_permission_allows(
                    knowledge_engine.workspace_role(workspace_id), 'api_keys:manage'
                )
            );
        CREATE POLICY service_key_create ON knowledge_engine.service_account_keys
            FOR INSERT TO ke_runtime WITH CHECK (
                knowledge_engine.service_key_write_allowed(
                    workspace_id, service_account_id, scopes, true
                )
            );
        CREATE POLICY service_key_revoke ON knowledge_engine.service_account_keys
            FOR UPDATE TO ke_runtime USING (
                knowledge_engine.service_key_write_allowed(
                    workspace_id, service_account_id, scopes, false
                )
            ) WITH CHECK (
                revoked_at IS NOT NULL AND knowledge_engine.service_scopes_delegable(
                    knowledge_engine.workspace_role(workspace_id), scopes
                )
            );
        """
    )
    _replace_read_policies(service_accounts=True)


def downgrade() -> None:
    _replace_read_policies(service_accounts=False)
    op.execute(
        """
        DROP TABLE knowledge_engine.service_account_keys;
        DROP TABLE knowledge_engine.service_accounts;
        DROP FUNCTION knowledge_engine._guard_service_record();
        """
    )
    for signature in reversed(_RUNTIME_FUNCTIONS):
        op.execute(f"DROP FUNCTION knowledge_engine.{signature}")
    _replace_workspace_helpers(service_accounts=False)
