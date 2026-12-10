"""Add integration-owned workspaces and namespace-scoped provisioning."""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

_RUNTIME_FUNCTIONS = (
    "provisioning_candidate(uuid)",
    "provision_workspace(uuid, bytea, text, text, uuid, text, text, text[])",
    "issue_bootstrap_key(uuid, bytea, text, uuid, bytea, text[], integer)",
    "list_bootstrap_keys(uuid, bytea, text, uuid, integer)",
    "revoke_bootstrap_key(uuid, bytea, text, uuid)",
)
_PRIVATE_FUNCTIONS = (
    "_provisioning_owner_guard()",
    "_assert_provisioning_credential(uuid, bytea, text)",
    "_provisioning_target(uuid, bytea, text, boolean)",
    "_bootstrap_key_metadata(knowledge_engine.service_account_keys)",
)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE knowledge_engine.provisioning_integrations (
            id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
            name text NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 120),
            status text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'suspended')),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.statement_timestamp()
        );

        CREATE TABLE knowledge_engine.provisioning_credentials (
            id uuid PRIMARY KEY,
            integration_id uuid NOT NULL
                REFERENCES knowledge_engine.provisioning_integrations(id),
            digest bytea NOT NULL CHECK (octet_length(digest) = 32),
            scopes text[] NOT NULL CHECK (scopes IN (
                ARRAY['workspaces:provision']::text[],
                ARRAY['bootstrap_keys:manage']::text[],
                ARRAY['bootstrap_keys:manage', 'workspaces:provision']::text[]
            )),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.statement_timestamp(),
            expires_at timestamptz NOT NULL,
            revoked_at timestamptz,
            CHECK (expires_at > created_at
                AND expires_at <= created_at + interval '2160 hours')
        );
        CREATE INDEX provisioning_credentials_integration_idx
            ON knowledge_engine.provisioning_credentials(integration_id, id);

        ALTER TABLE knowledge_engine.workspaces
            ALTER COLUMN owner_user_id DROP NOT NULL,
            ADD COLUMN owner_integration_id uuid
                REFERENCES knowledge_engine.provisioning_integrations(id),
            ADD CONSTRAINT workspace_exactly_one_owner CHECK (
                (owner_user_id IS NULL) <> (owner_integration_id IS NULL)
                AND (type = 'organization' OR owner_integration_id IS NULL)
            ),
            ADD UNIQUE (id, owner_user_id),
            ADD UNIQUE (id, owner_integration_id);
        ALTER TABLE knowledge_engine.workspace_memberships
            ADD COLUMN human_owner_user_id uuid
                GENERATED ALWAYS AS (CASE WHEN role = 'owner' THEN user_id END) STORED,
            ADD CONSTRAINT membership_owner_matches_workspace
                FOREIGN KEY (workspace_id, human_owner_user_id)
                REFERENCES knowledge_engine.workspaces(id, owner_user_id)
                DEFERRABLE INITIALLY DEFERRED;

        ALTER TABLE knowledge_engine.service_accounts
            ALTER COLUMN created_by DROP NOT NULL,
            ADD COLUMN created_by_integration_id uuid,
            ADD CONSTRAINT service_account_exactly_one_creator
                CHECK ((created_by IS NULL) <> (created_by_integration_id IS NULL)),
            ADD CONSTRAINT service_account_integration_creator_fk
                FOREIGN KEY (workspace_id, created_by_integration_id)
                REFERENCES knowledge_engine.workspaces(id, owner_integration_id);
        ALTER TABLE knowledge_engine.service_account_keys
            ALTER COLUMN created_by DROP NOT NULL,
            ADD COLUMN created_by_integration_id uuid,
            ADD CONSTRAINT service_key_exactly_one_creator
                CHECK ((created_by IS NULL) <> (created_by_integration_id IS NULL)),
            ADD CONSTRAINT service_key_integration_creator_fk
                FOREIGN KEY (workspace_id, created_by_integration_id)
                REFERENCES knowledge_engine.workspaces(id, owner_integration_id);
        GRANT SELECT (created_by_integration_id)
            ON knowledge_engine.service_account_keys TO ke_runtime;

        CREATE TABLE knowledge_engine.provisioned_workspaces (
            integration_id uuid NOT NULL,
            external_ref text COLLATE "C" NOT NULL
                CHECK (external_ref ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
            workspace_id uuid NOT NULL UNIQUE,
            service_account_id uuid NOT NULL UNIQUE,
            original_request jsonb NOT NULL,
            PRIMARY KEY (integration_id, external_ref),
            FOREIGN KEY (workspace_id, integration_id)
                REFERENCES knowledge_engine.workspaces(id, owner_integration_id),
            FOREIGN KEY (workspace_id, service_account_id)
                REFERENCES knowledge_engine.service_accounts(workspace_id, id)
        );
    """)
    op.execute("""
        CREATE FUNCTION knowledge_engine._provisioning_owner_guard()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF TG_TABLE_NAME = 'workspaces' THEN
                IF NEW.owner_integration_id IS DISTINCT FROM OLD.owner_integration_id
                THEN
                    RAISE EXCEPTION 'Immutable integration owner'
                        USING ERRCODE = '23514';
                END IF;
            ELSIF NEW.created_by_integration_id IS DISTINCT FROM
                OLD.created_by_integration_id
            THEN
                RAISE EXCEPTION 'Immutable integration creator' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER workspace_integration_owner_guard
            BEFORE UPDATE ON knowledge_engine.workspaces
            FOR EACH ROW EXECUTE FUNCTION knowledge_engine._provisioning_owner_guard();
        CREATE TRIGGER service_account_integration_creator_guard
            BEFORE UPDATE ON knowledge_engine.service_accounts
            FOR EACH ROW EXECUTE FUNCTION knowledge_engine._provisioning_owner_guard();
        CREATE TRIGGER service_key_integration_creator_guard
            BEFORE UPDATE ON knowledge_engine.service_account_keys
            FOR EACH ROW EXECUTE FUNCTION knowledge_engine._provisioning_owner_guard();

        CREATE POLICY service_key_migrate_revoke
            ON knowledge_engine.service_account_keys
            FOR UPDATE TO ke_migrate USING (true) WITH CHECK (revoked_at IS NOT NULL);
    """)
    for table in (
        "provisioning_integrations",
        "provisioning_credentials",
        "provisioned_workspaces",
    ):
        op.execute(f"""
            REVOKE ALL ON knowledge_engine.{table} FROM PUBLIC, ke_runtime;
            ALTER TABLE knowledge_engine.{table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE knowledge_engine.{table} FORCE ROW LEVEL SECURITY;
            CREATE POLICY {table}_operator_read ON knowledge_engine.{table}
                FOR SELECT TO ke_migrate USING (true);
            CREATE POLICY {table}_operator_insert ON knowledge_engine.{table}
                FOR INSERT TO ke_migrate WITH CHECK (true);
        """)
    for table in ("provisioning_integrations", "provisioning_credentials"):
        op.execute(f"""
            CREATE POLICY {table}_operator_update ON knowledge_engine.{table}
                FOR UPDATE TO ke_migrate USING (true) WITH CHECK (true);
        """)
    _provisioning_functions()
    _bootstrap_functions()
    for signature in _RUNTIME_FUNCTIONS + _PRIVATE_FUNCTIONS:
        op.execute(f"""
            REVOKE ALL ON FUNCTION knowledge_engine.{signature} FROM PUBLIC, ke_runtime
        """)
    for signature in _RUNTIME_FUNCTIONS:
        op.execute(f"""
            GRANT EXECUTE ON FUNCTION knowledge_engine.{signature} TO ke_runtime
        """)


def _provisioning_functions() -> None:
    op.execute("""
        CREATE FUNCTION knowledge_engine.provisioning_candidate(public_id uuid)
        RETURNS TABLE (digest bytea) LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
            SELECT c.digest FROM knowledge_engine.provisioning_credentials AS c
            JOIN knowledge_engine.provisioning_integrations AS i
                ON i.id = c.integration_id
            WHERE c.id = public_id AND c.revoked_at IS NULL
                AND c.expires_at > pg_catalog.statement_timestamp()
                AND i.status = 'active'
        $$;

        CREATE FUNCTION knowledge_engine._assert_provisioning_credential(
            public_id uuid, secret bytea, permission_id text
        )
        RETURNS uuid LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE
            integration uuid;
            computed_digest bytea;
            granted_scopes text[];
        BEGIN
            IF secret IS NULL OR octet_length(secret) <> 32 THEN
                RAISE EXCEPTION 'Unauthorized' USING ERRCODE = 'KE401';
            END IF;
            computed_digest := pg_catalog.sha256(
                pg_catalog.convert_to('knowledge-engine:provisioning-key:v1', 'UTF8')
                || pg_catalog.decode('00', 'hex') || pg_catalog.uuid_send(public_id)
                || secret
            );
            SELECT c.integration_id INTO integration
            FROM knowledge_engine.provisioning_credentials AS c
            WHERE c.id = public_id AND c.digest = computed_digest
                AND c.revoked_at IS NULL
                AND c.expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Unauthorized' USING ERRCODE = 'KE401';
            END IF;

            PERFORM i.id FROM knowledge_engine.provisioning_integrations AS i
            WHERE i.id = integration AND i.status = 'active' FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Unauthorized' USING ERRCODE = 'KE401';
            END IF;
            SELECT c.scopes INTO granted_scopes
            FROM knowledge_engine.provisioning_credentials AS c
            WHERE c.id = public_id AND c.integration_id = integration
                AND c.digest = computed_digest AND c.revoked_at IS NULL
                AND c.expires_at > pg_catalog.clock_timestamp() FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Unauthorized' USING ERRCODE = 'KE401';
            END IF;
            IF (permission_id = ANY (granted_scopes)) IS NOT TRUE THEN
                RAISE EXCEPTION 'Forbidden' USING ERRCODE = 'KE403';
            END IF;
            RETURN integration;
        END;
        $$;

        CREATE FUNCTION knowledge_engine.provision_workspace(
            public_id uuid, secret bytea, ref text, workspace_name text, admin_id uuid,
            account_name text, account_description text, account_scopes text[]
        )
        RETURNS TABLE (workspace_id uuid, service_account_id uuid, replayed boolean)
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE
            integration uuid;
            request jsonb;
            existing knowledge_engine.provisioned_workspaces%ROWTYPE;
            new_workspace uuid;
            new_account uuid;
        BEGIN
            integration := knowledge_engine._assert_provisioning_credential(
                public_id, secret, 'workspaces:provision'
            );
            IF ref IS NULL OR ref !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'
                OR NOT knowledge_engine.service_scope_set_valid(account_scopes)
            THEN RAISE EXCEPTION 'Invalid request' USING ERRCODE = 'KE422'; END IF;

            PERFORM pg_catalog.pg_advisory_xact_lock(
                pg_catalog.hashtextextended(integration::text || '/' || ref, 60006)
            );
            PERFORM knowledge_engine._assert_provisioning_credential(
                public_id, secret, 'workspaces:provision'
            );
            request := pg_catalog.jsonb_build_object(
                'name', workspace_name, 'initial_admin_user_id', admin_id,
                'service_account', pg_catalog.jsonb_build_object(
                    'name', account_name, 'description', account_description,
                    'allowed_scopes', ARRAY(SELECT s FROM unnest(account_scopes) AS s
                        ORDER BY s)
                )
            );
            SELECT p.* INTO existing FROM knowledge_engine.provisioned_workspaces AS p
            WHERE p.integration_id = integration AND p.external_ref = ref;
            IF FOUND THEN
                IF existing.original_request IS DISTINCT FROM request THEN
                    RAISE EXCEPTION 'Provisioning request conflicts'
                        USING ERRCODE = 'KE409';
                END IF;
                RETURN QUERY
                    SELECT existing.workspace_id, existing.service_account_id, true;
                RETURN;
            END IF;

            IF admin_id IS NOT NULL THEN
                PERFORM u.id FROM knowledge_engine.users AS u
                WHERE u.id = admin_id AND u.status = 'active' FOR SHARE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Initial admin unavailable' USING ERRCODE = 'KE422';
                END IF;
            END IF;
            INSERT INTO knowledge_engine.workspaces (name, type, owner_integration_id)
            VALUES (workspace_name, 'organization', integration)
            RETURNING id INTO new_workspace;
            IF admin_id IS NOT NULL THEN
                INSERT INTO knowledge_engine.workspace_memberships
                    (workspace_id, workspace_type, user_id, role)
                VALUES (new_workspace, 'organization', admin_id, 'admin');
            END IF;
            INSERT INTO knowledge_engine.service_accounts (
                workspace_id, name, description, allowed_scopes, created_by,
                created_by_integration_id
            )
            VALUES (
                new_workspace, account_name, account_description, account_scopes, NULL,
                integration
            ) RETURNING id INTO new_account;
            INSERT INTO knowledge_engine.provisioned_workspaces (
                integration_id, external_ref, workspace_id, service_account_id,
                original_request
            ) VALUES (integration, ref, new_workspace, new_account, request);
            RETURN QUERY SELECT new_workspace, new_account, false;
        END;
        $$;
    """)


def _bootstrap_functions() -> None:
    op.execute("""
        CREATE FUNCTION knowledge_engine._provisioning_target(
            public_id uuid, secret bytea, ref text, mutating boolean
        )
        RETURNS knowledge_engine.provisioned_workspaces
        LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE
            integration uuid;
            selected knowledge_engine.provisioned_workspaces%ROWTYPE;
            workspace_status text;
        BEGIN
            integration := knowledge_engine._assert_provisioning_credential(
                public_id, secret, 'bootstrap_keys:manage'
            );
            SELECT p.* INTO selected FROM knowledge_engine.provisioned_workspaces AS p
            WHERE p.integration_id = integration AND p.external_ref = ref;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Not found' USING ERRCODE = 'KE404';
            END IF;
            IF mutating THEN
                SELECT w.status INTO workspace_status
                FROM knowledge_engine.workspaces AS w
                WHERE w.id = selected.workspace_id
                    AND w.owner_integration_id = integration
                FOR NO KEY UPDATE;
                IF NOT FOUND OR workspace_status <> 'active' THEN
                    RAISE EXCEPTION 'Workspace inactive' USING ERRCODE = 'KE409';
                END IF;
                PERFORM a.id FROM knowledge_engine.service_accounts AS a
                WHERE a.workspace_id = selected.workspace_id
                    AND a.id = selected.service_account_id FOR NO KEY UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Not found' USING ERRCODE = 'KE404';
                END IF;
                PERFORM knowledge_engine._assert_provisioning_credential(
                    public_id, secret, 'bootstrap_keys:manage'
                );
            END IF;
            RETURN selected;
        END;
        $$;

        CREATE FUNCTION knowledge_engine._bootstrap_key_metadata(
            key_row knowledge_engine.service_account_keys
        )
        RETURNS jsonb LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp
        RETURN pg_catalog.jsonb_build_object(
            'id', key_row.id, 'workspace_id', key_row.workspace_id,
            'service_account_id', key_row.service_account_id,
            'created_by', key_row.created_by,
            'created_by_integration_id', key_row.created_by_integration_id,
            'scopes', key_row.scopes, 'created_at', key_row.created_at,
            'expires_at', key_row.expires_at, 'revoked_at', key_row.revoked_at
        );

        CREATE FUNCTION knowledge_engine.issue_bootstrap_key(
            public_id uuid, secret bytea, ref text, new_id uuid, new_digest bytea,
            requested_scopes text[], lifetime_days integer
        )
        RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE
            selected knowledge_engine.provisioned_workspaces%ROWTYPE;
            account knowledge_engine.service_accounts%ROWTYPE;
            issued knowledge_engine.service_account_keys%ROWTYPE;
        BEGIN
            selected := knowledge_engine._provisioning_target(
                public_id, secret, ref, true
            );
            IF lifetime_days IS NULL OR lifetime_days NOT BETWEEN 1 AND 90
                OR NOT knowledge_engine.service_scope_set_valid(requested_scopes)
                OR cardinality(requested_scopes) < 1
            THEN RAISE EXCEPTION 'Invalid key request' USING ERRCODE = 'KE422'; END IF;
            SELECT a.* INTO STRICT account FROM knowledge_engine.service_accounts AS a
            WHERE a.workspace_id = selected.workspace_id
                AND a.id = selected.service_account_id;
            IF account.status <> 'active' THEN
                RAISE EXCEPTION 'Service account suspended' USING ERRCODE = 'KE409';
            END IF;
            IF NOT requested_scopes <@ account.allowed_scopes THEN
                RAISE EXCEPTION 'Key scopes exceed ceiling' USING ERRCODE = 'KE403';
            END IF;
            INSERT INTO knowledge_engine.service_account_keys (
                id, workspace_id, service_account_id, scopes, digest, expires_at,
                created_by, created_by_integration_id
            ) VALUES (
                new_id, selected.workspace_id, selected.service_account_id,
                requested_scopes, new_digest,
                pg_catalog.statement_timestamp()
                    + pg_catalog.make_interval(hours => lifetime_days * 24),
                NULL, selected.integration_id
            ) RETURNING * INTO issued;
            RETURN knowledge_engine._bootstrap_key_metadata(issued);
        END;
        $$;

        CREATE FUNCTION knowledge_engine.list_bootstrap_keys(
            public_id uuid, secret bytea, ref text, after_id uuid, page_size integer
        )
        RETURNS SETOF jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE selected knowledge_engine.provisioned_workspaces%ROWTYPE;
        BEGIN
            selected := knowledge_engine._provisioning_target(
                public_id, secret, ref, false
            );
            RETURN QUERY
                SELECT knowledge_engine._bootstrap_key_metadata(k)
                FROM knowledge_engine.service_account_keys AS k
                WHERE k.workspace_id = selected.workspace_id
                    AND k.service_account_id = selected.service_account_id
                    AND k.created_by_integration_id = selected.integration_id
                    AND (after_id IS NULL OR k.id > after_id)
                ORDER BY k.id LIMIT least(greatest(page_size, 1), 101);
        END;
        $$;

        CREATE FUNCTION knowledge_engine.revoke_bootstrap_key(
            public_id uuid, secret bytea, ref text, target_id uuid
        )
        RETURNS void LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE selected knowledge_engine.provisioned_workspaces%ROWTYPE;
        BEGIN
            selected := knowledge_engine._provisioning_target(
                public_id, secret, ref, true
            );
            UPDATE knowledge_engine.service_account_keys AS k
            SET revoked_at = coalesce(k.revoked_at, pg_catalog.statement_timestamp())
            WHERE k.workspace_id = selected.workspace_id
                AND k.service_account_id = selected.service_account_id
                AND k.created_by_integration_id = selected.integration_id
                AND k.id = target_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Not found' USING ERRCODE = 'KE404';
            END IF;
        END;
        $$;
    """)


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM knowledge_engine.workspaces
                WHERE owner_integration_id IS NOT NULL
            ) OR EXISTS (
                SELECT FROM knowledge_engine.provisioning_integrations
            ) THEN
                RAISE EXCEPTION 'Provisioning data prevents downgrading to 0005';
            END IF;
        END;
        $$;
    """)
    for signature in reversed(_RUNTIME_FUNCTIONS):
        op.execute(f"DROP FUNCTION knowledge_engine.{signature}")
    op.execute("""
        DROP TRIGGER service_key_integration_creator_guard
            ON knowledge_engine.service_account_keys;
        DROP TRIGGER service_account_integration_creator_guard
            ON knowledge_engine.service_accounts;
        DROP TRIGGER workspace_integration_owner_guard ON knowledge_engine.workspaces;
        DROP POLICY service_key_migrate_revoke ON knowledge_engine.service_account_keys;
    """)
    for signature in reversed(_PRIVATE_FUNCTIONS):
        op.execute(f"DROP FUNCTION knowledge_engine.{signature}")
    op.execute("""
        DROP TABLE knowledge_engine.provisioned_workspaces;
        ALTER TABLE knowledge_engine.service_account_keys
            DROP COLUMN created_by_integration_id, ALTER COLUMN created_by SET NOT NULL;
        ALTER TABLE knowledge_engine.service_accounts
            DROP COLUMN created_by_integration_id, ALTER COLUMN created_by SET NOT NULL;
        ALTER TABLE knowledge_engine.workspace_memberships
            DROP COLUMN human_owner_user_id;
        ALTER TABLE knowledge_engine.workspaces
            DROP CONSTRAINT workspaces_id_owner_user_id_key,
            DROP COLUMN owner_integration_id, ALTER COLUMN owner_user_id SET NOT NULL;
        DROP TABLE knowledge_engine.provisioning_credentials;
        DROP TABLE knowledge_engine.provisioning_integrations;
    """)
