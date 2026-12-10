"""Workspace knowledge bases, retrieval settings, and immutable indexing versions."""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

_CREATE = (
    "create_knowledge_base(uuid, text, text, integer, text, text, "
    "integer, integer, integer)"
)
_PUBLISH = (
    "publish_indexing_profile(uuid, uuid, integer, text, text, "
    "integer, integer, integer)"
)


def _workspace_permissions(*, enabled: bool) -> None:
    readable = ", 'knowledge_bases:read'" if enabled else ""
    editable = ", 'knowledge_bases:create', 'knowledge_bases:update'" if enabled else ""
    deletable = ", 'knowledge_bases:delete'" if enabled else ""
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
                    'service_accounts:manage', 'api_keys:manage'
                    {readable}{editable}{deletable}
                )
                WHEN 'admin' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage', 'service_accounts:manage', 'api_keys:manage'
                    {readable}{editable}{deletable}
                )
                WHEN 'editor' THEN permission_id IN (
                    'workspace:read', 'members:read'{readable}{editable}
                )
                WHEN 'viewer' THEN permission_id IN (
                    'workspace:read', 'members:read'{readable}
                )
                ELSE false
            END,
            false
        );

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
                'workspace:update', 'members:manage', 'ownership:transfer',
                'service_accounts:manage', 'api_keys:manage'{editable}{deletable}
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
    """)


def upgrade() -> None:
    _workspace_permissions(enabled=True)
    op.execute("""
        CREATE TABLE knowledge_engine.knowledge_bases (
            id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
            workspace_id uuid NOT NULL REFERENCES knowledge_engine.workspaces(id),
            name text NOT NULL CHECK (length(name) <= 120 AND name ~ '[^[:space:]]'),
            description text CHECK (length(description) <= 1000),
            retrieval_top_k integer NOT NULL DEFAULT 10
                CHECK (retrieval_top_k BETWEEN 1 AND 100),
            current_indexing_version integer NOT NULL DEFAULT 1
                CHECK (current_indexing_version >= 1),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.statement_timestamp(),
            updated_at timestamptz NOT NULL DEFAULT pg_catalog.statement_timestamp(),
            UNIQUE (workspace_id, id)
        );
        CREATE TABLE knowledge_engine.knowledge_base_indexing_profiles (
            workspace_id uuid NOT NULL,
            knowledge_base_id uuid NOT NULL,
            version integer NOT NULL CHECK (version >= 1),
            embedding_model_id text NOT NULL CHECK (
                length(embedding_model_id) <= 255
                    AND embedding_model_id ~ '[^[:space:]]'
            ),
            embedding_model_revision text NOT NULL CHECK (
                length(embedding_model_revision) <= 255
                    AND embedding_model_revision ~ '[^[:space:]]'
            ),
            embedding_dimensions integer NOT NULL
                CHECK (embedding_dimensions BETWEEN 1 AND 65536),
            chunk_size integer NOT NULL CHECK (chunk_size BETWEEN 1 AND 8192),
            chunk_overlap integer NOT NULL
                CHECK (chunk_overlap >= 0 AND chunk_overlap < chunk_size),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.statement_timestamp(),
            PRIMARY KEY (workspace_id, knowledge_base_id, version),
            FOREIGN KEY (workspace_id, knowledge_base_id)
                REFERENCES knowledge_engine.knowledge_bases(workspace_id, id)
                ON DELETE CASCADE
        );
        ALTER TABLE knowledge_engine.knowledge_bases
            ADD CONSTRAINT knowledge_base_current_profile_fk
            FOREIGN KEY (workspace_id, id, current_indexing_version)
            REFERENCES knowledge_engine.knowledge_base_indexing_profiles(
                workspace_id, knowledge_base_id, version
            ) DEFERRABLE INITIALLY DEFERRED;
    """)
    for table in ("knowledge_bases", "knowledge_base_indexing_profiles"):
        op.execute(f"""
            REVOKE ALL ON knowledge_engine.{table} FROM PUBLIC, ke_runtime;
            ALTER TABLE knowledge_engine.{table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE knowledge_engine.{table} FORCE ROW LEVEL SECURITY;
            GRANT SELECT ON knowledge_engine.{table} TO ke_runtime;
            CREATE POLICY {table}_owner_read ON knowledge_engine.{table}
                FOR SELECT TO ke_migrate USING (true);
            CREATE POLICY {table}_owner_insert ON knowledge_engine.{table}
                FOR INSERT TO ke_migrate WITH CHECK (true);
            CREATE POLICY {table}_read ON knowledge_engine.{table}
                FOR SELECT TO ke_runtime USING (
                    knowledge_engine.workspace_permission_allows(
                        knowledge_engine.workspace_role(workspace_id),
                    'knowledge_bases:read'
                    )
                );
        """)
    op.execute("""
        GRANT UPDATE (name, description, retrieval_top_k), DELETE
            ON knowledge_engine.knowledge_bases TO ke_runtime;
        CREATE POLICY knowledge_bases_owner_update ON knowledge_engine.knowledge_bases
            FOR UPDATE TO ke_migrate USING (true) WITH CHECK (true);
        CREATE POLICY knowledge_bases_update ON knowledge_engine.knowledge_bases
            FOR UPDATE TO ke_runtime USING (
                knowledge_engine.workspace_write_role(
                    workspace_id, NULL, 'knowledge_bases:update'
                ) IS NOT NULL
            ) WITH CHECK (
                knowledge_engine.workspace_permission_allows(
                    knowledge_engine.workspace_role(workspace_id),
                    'knowledge_bases:update'
                )
            );
        CREATE POLICY knowledge_bases_delete ON knowledge_engine.knowledge_bases
            FOR DELETE TO ke_runtime USING (
                knowledge_engine.workspace_write_role(
                    workspace_id, NULL, 'knowledge_bases:delete'
                ) IS NOT NULL
            );
        CREATE FUNCTION knowledge_engine._touch_knowledge_base()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            NEW.updated_at := pg_catalog.statement_timestamp();
            RETURN NEW;
        END;
        $$;
        REVOKE ALL ON FUNCTION knowledge_engine._touch_knowledge_base() FROM PUBLIC;
        CREATE TRIGGER knowledge_base_updated_at BEFORE UPDATE
            ON knowledge_engine.knowledge_bases
            FOR EACH ROW EXECUTE FUNCTION knowledge_engine._touch_knowledge_base();
    """)
    _publish_functions()
    for signature in (_CREATE, _PUBLISH):
        op.execute(f"REVOKE ALL ON FUNCTION knowledge_engine.{signature} FROM PUBLIC")
        op.execute(
            f"GRANT EXECUTE ON FUNCTION knowledge_engine.{signature} TO ke_runtime"
        )


def _publish_functions() -> None:
    op.execute("""
        CREATE FUNCTION knowledge_engine.create_knowledge_base(
            scope_id uuid, kb_name text, kb_description text, top_k integer,
            model_id text, model_revision text, dimensions integer,
            size_in_tokens integer, overlap_in_tokens integer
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
                chunk_size, chunk_overlap
            ) VALUES (
                scope_id, kb_id, 1, model_id,
                model_revision, dimensions, size_in_tokens, overlap_in_tokens
            );
            RETURN kb_id;
        END;
        $$;

        CREATE FUNCTION knowledge_engine.publish_indexing_profile(
            scope_id uuid, kb_id uuid, expected_version integer,
            model_id text, model_revision text, dimensions integer,
            size_in_tokens integer, overlap_in_tokens integer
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
                chunk_size, chunk_overlap
            ) VALUES (
                scope_id, kb_id, current_version + 1, model_id,
                model_revision, dimensions, size_in_tokens, overlap_in_tokens
            );
            UPDATE knowledge_engine.knowledge_bases SET current_indexing_version =
                current_version + 1 WHERE workspace_id = scope_id AND id = kb_id;
            RETURN current_version + 1;
        END;
        $$;
    """)


def downgrade() -> None:
    for signature in (_PUBLISH, _CREATE):
        op.execute(f"DROP FUNCTION knowledge_engine.{signature}")
    op.execute("""
        ALTER TABLE knowledge_engine.knowledge_bases
            DROP CONSTRAINT knowledge_base_current_profile_fk;
        DROP TABLE knowledge_engine.knowledge_base_indexing_profiles;
        DROP TABLE knowledge_engine.knowledge_bases;
        DROP FUNCTION knowledge_engine._touch_knowledge_base();
    """)
    _workspace_permissions(enabled=False)
