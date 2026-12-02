"""Add workspaces, membership invariants, and scoped PostgreSQL access."""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_MEMBER_WRITE = """
    CASE knowledge_engine.workspace_write_role(workspace_id, {target})
        WHEN 'owner' THEN role IN ('admin', 'editor', 'viewer')
        WHEN 'admin' THEN role IN ('editor', 'viewer')
        ELSE false
    END
"""
_FUNCTIONS = (
    ("_workspace_context_uuid(text)", False),
    ("_touch_workspace_row()", False),
    ("workspace_role(uuid)", True),
    ("workspace_write_role(uuid, uuid)", True),
    ("list_own_workspaces(uuid, integer)", True),
    ("create_owned_workspace(text, text)", True),
    ("_move_workspace_owner(uuid, uuid, uuid)", False),
    ("transfer_workspace_owner(uuid, uuid)", True),
    ("recover_workspace_owner(uuid, uuid)", False),
)


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE knowledge_engine.workspaces (
            id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
            name text NOT NULL CHECK (length(name) <= 120 AND name ~ '[^[:space:]]'),
            type text NOT NULL CHECK (type IN ('personal', 'organization')),
            status text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'archived')),
            owner_user_id uuid NOT NULL REFERENCES knowledge_engine.users (id),
            owner_role text GENERATED ALWAYS AS ('owner'::text) STORED NOT NULL,
            created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
            updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
            UNIQUE (id, type)
        );

        CREATE TABLE knowledge_engine.workspace_memberships (
            workspace_id uuid NOT NULL,
            workspace_type text NOT NULL,
            user_id uuid NOT NULL REFERENCES knowledge_engine.users (id),
            role text NOT NULL CHECK (role IN ('owner', 'admin', 'editor', 'viewer')),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
            updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),
            PRIMARY KEY (workspace_id, user_id),
            UNIQUE (workspace_id, user_id, role),
            FOREIGN KEY (workspace_id, workspace_type)
                REFERENCES knowledge_engine.workspaces (id, type),
            CHECK (workspace_type = 'organization' OR role = 'owner')
        );

        CREATE INDEX workspace_memberships_user_idx
            ON knowledge_engine.workspace_memberships (user_id, workspace_id);
        CREATE UNIQUE INDEX workspace_one_owner_idx
            ON knowledge_engine.workspace_memberships (workspace_id)
            WHERE role = 'owner';

        ALTER TABLE knowledge_engine.workspaces
            ADD CONSTRAINT workspace_owner_membership_fk
            FOREIGN KEY (id, owner_user_id, owner_role)
            REFERENCES knowledge_engine.workspace_memberships
                (workspace_id, user_id, role)
            ON UPDATE NO ACTION ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED;
        """
    )
    op.execute(
        """
        CREATE FUNCTION knowledge_engine._workspace_context_uuid(setting_name text)
        RETURNS uuid LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp
        RETURN CASE
            WHEN pg_catalog.pg_input_is_valid(
                pg_catalog.current_setting(setting_name, true), 'uuid'
            )
            THEN pg_catalog.current_setting(setting_name, true)::uuid
        END;

        CREATE FUNCTION knowledge_engine._touch_workspace_row()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF TG_TABLE_NAME = 'workspaces' THEN
                IF NEW.type IS DISTINCT FROM OLD.type OR (
                    OLD.type = 'personal' AND
                    NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id
                ) THEN
                    RAISE EXCEPTION 'Immutable workspace identity'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            NEW.updated_at := pg_catalog.statement_timestamp();
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER workspace_updated_at BEFORE UPDATE ON knowledge_engine.workspaces
            FOR EACH ROW EXECUTE FUNCTION knowledge_engine._touch_workspace_row();
        CREATE TRIGGER workspace_membership_updated_at
            BEFORE UPDATE ON knowledge_engine.workspace_memberships
            FOR EACH ROW EXECUTE FUNCTION knowledge_engine._touch_workspace_row();

        CREATE FUNCTION knowledge_engine.workspace_role(scope_id uuid)
        RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        RETURN (
            SELECT m.role FROM knowledge_engine.workspace_memberships AS m
            JOIN knowledge_engine.users AS u ON u.id = m.user_id AND u.status = 'active'
            WHERE m.workspace_id = scope_id
                AND m.user_id = knowledge_engine._workspace_context_uuid('ke.actor_id')
                AND scope_id =
                    knowledge_engine._workspace_context_uuid('ke.workspace_id')
        );

        CREATE FUNCTION knowledge_engine.workspace_write_role(
            scope_id uuid, target_id uuid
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
            IF actor_role IS NULL OR actor_role NOT IN ('owner', 'admin') THEN
                RETURN NULL;
            END IF;
            PERFORM w.id FROM knowledge_engine.workspaces AS w
            WHERE w.id = scope_id AND w.status = 'active' FOR NO KEY UPDATE;
            IF NOT FOUND THEN RETURN NULL; END IF;

            PERFORM u.id FROM knowledge_engine.users AS u
            WHERE u.id IN (actor_id, target_id) AND u.status = 'active'
            ORDER BY u.id FOR SHARE;
            GET DIAGNOSTICS locked_users = ROW_COUNT;
            IF locked_users <> required_users THEN RETURN NULL; END IF;

            RETURN knowledge_engine.workspace_role(scope_id);
        END;
        $$;

        CREATE FUNCTION knowledge_engine.list_own_workspaces(
            after_id uuid, page_size int
        )
        RETURNS SETOF knowledge_engine.workspaces LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
            SELECT w.* FROM knowledge_engine.workspaces AS w
            JOIN knowledge_engine.workspace_memberships AS m ON m.workspace_id = w.id
            JOIN knowledge_engine.users AS u ON u.id = m.user_id AND u.status = 'active'
            WHERE m.user_id = knowledge_engine._workspace_context_uuid('ke.actor_id')
                AND (after_id IS NULL OR w.id > after_id)
            ORDER BY w.id
            LIMIT least(greatest(page_size, 1), 101)
        $$;

        CREATE FUNCTION knowledge_engine.create_owned_workspace(
            workspace_name text, workspace_kind text
        )
        RETURNS SETOF knowledge_engine.workspaces
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE
            actor_id uuid := knowledge_engine._workspace_context_uuid('ke.actor_id');
            new_workspace knowledge_engine.workspaces%ROWTYPE;
        BEGIN
            PERFORM u.id FROM knowledge_engine.users AS u
            WHERE u.id = actor_id AND u.status = 'active' FOR SHARE;
            IF NOT FOUND THEN RETURN; END IF;

            INSERT INTO knowledge_engine.workspaces (name, type, owner_user_id)
            VALUES (workspace_name, workspace_kind, actor_id)
            RETURNING * INTO new_workspace;
            INSERT INTO knowledge_engine.workspace_memberships
                (workspace_id, workspace_type, user_id, role)
            VALUES (new_workspace.id, new_workspace.type, actor_id, 'owner');
            RETURN NEXT new_workspace;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION knowledge_engine._move_workspace_owner(scope_id uuid,
                                                                old_owner_id uuid,
                                                                new_owner_id uuid)
        RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            UPDATE knowledge_engine.workspace_memberships
            SET role = 'admin' WHERE workspace_id = scope_id AND user_id = old_owner_id;
            UPDATE knowledge_engine.workspace_memberships
            SET role = 'owner' WHERE workspace_id = scope_id AND user_id = new_owner_id;
            UPDATE knowledge_engine.workspaces SET owner_user_id = new_owner_id
            WHERE id = scope_id;
        END;
        $$;

        CREATE FUNCTION knowledge_engine.transfer_workspace_owner(scope_id uuid,
                                                                   new_owner_id uuid)
        RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE old_owner_id uuid;
        BEGIN
            IF new_owner_id IS NULL OR
                knowledge_engine.workspace_write_role(scope_id, new_owner_id)
                    IS DISTINCT FROM 'owner'
            THEN RETURN false; END IF;
            SELECT w.owner_user_id INTO old_owner_id
            FROM knowledge_engine.workspaces AS w
            WHERE w.id = scope_id AND w.type = 'organization';
            IF NOT FOUND OR new_owner_id = old_owner_id THEN RETURN false; END IF;
            IF NOT EXISTS (
                SELECT FROM knowledge_engine.workspace_memberships AS m
                WHERE m.workspace_id = scope_id AND m.user_id = new_owner_id
            ) THEN RETURN false; END IF;
            PERFORM knowledge_engine._move_workspace_owner(
                scope_id, old_owner_id, new_owner_id
            );
            RETURN true;
        END;
        $$;

        CREATE FUNCTION knowledge_engine.recover_workspace_owner(scope_id uuid,
                                                                  new_owner_id uuid)
        RETURNS boolean LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE
            old_owner_id uuid;
            locked_users integer;
        BEGIN
            SELECT w.owner_user_id INTO old_owner_id
            FROM knowledge_engine.workspaces AS w
            WHERE w.id = scope_id AND w.type = 'organization' AND w.status = 'active'
            FOR NO KEY UPDATE;
            IF NOT FOUND OR new_owner_id IS NULL OR new_owner_id = old_owner_id
                THEN RETURN false; END IF;
            PERFORM u.id FROM knowledge_engine.users AS u
            WHERE (u.id = old_owner_id AND u.status = 'suspended')
                OR (u.id = new_owner_id AND u.status = 'active' AND EXISTS (
                    SELECT FROM knowledge_engine.workspace_memberships AS m
                    WHERE m.workspace_id = scope_id AND m.user_id = u.id
                ))
            ORDER BY u.id FOR SHARE;
            GET DIAGNOSTICS locked_users = ROW_COUNT;
            IF locked_users <> 2 THEN RETURN false; END IF;
            PERFORM knowledge_engine._move_workspace_owner(
                scope_id, old_owner_id, new_owner_id
            );
            RETURN true;
        END;
        $$;
        """
    )
    for signature, runtime in _FUNCTIONS:
        op.execute(
            f"REVOKE ALL ON FUNCTION knowledge_engine.{signature} "
            "FROM PUBLIC, ke_runtime"
        )
        if runtime:
            op.execute(
                f"GRANT EXECUTE ON FUNCTION knowledge_engine.{signature} TO ke_runtime"
            )

    op.execute(
        """
        REVOKE ALL ON
            knowledge_engine.workspaces, knowledge_engine.workspace_memberships
            FROM PUBLIC, ke_runtime;
        GRANT SELECT ON
            knowledge_engine.workspaces, knowledge_engine.workspace_memberships
            TO ke_runtime;
        GRANT UPDATE (name) ON knowledge_engine.workspaces TO ke_runtime;
        GRANT INSERT (workspace_id, workspace_type, user_id, role),
            UPDATE (role), DELETE
            ON knowledge_engine.workspace_memberships TO ke_runtime;

        ALTER TABLE knowledge_engine.workspaces ENABLE ROW LEVEL SECURITY;
        ALTER TABLE knowledge_engine.workspaces FORCE ROW LEVEL SECURITY;
        ALTER TABLE knowledge_engine.workspace_memberships ENABLE ROW LEVEL SECURITY;
        ALTER TABLE knowledge_engine.workspace_memberships FORCE ROW LEVEL SECURITY;

        CREATE POLICY workspace_migration_read ON knowledge_engine.workspaces
            FOR SELECT TO ke_migrate USING (true);
        CREATE POLICY workspace_migration_insert ON knowledge_engine.workspaces
            FOR INSERT TO ke_migrate WITH CHECK (true);
        CREATE POLICY workspace_migration_update ON knowledge_engine.workspaces
            FOR UPDATE TO ke_migrate USING (true) WITH CHECK (true);
        CREATE POLICY membership_migration_read
            ON knowledge_engine.workspace_memberships
            FOR SELECT TO ke_migrate USING (true);
        CREATE POLICY membership_migration_insert
            ON knowledge_engine.workspace_memberships
            FOR INSERT TO ke_migrate WITH CHECK (true);
        CREATE POLICY membership_migration_update
            ON knowledge_engine.workspace_memberships
            FOR UPDATE TO ke_migrate USING (true) WITH CHECK (true);
        CREATE POLICY workspace_read ON knowledge_engine.workspaces FOR SELECT
            TO ke_runtime USING (knowledge_engine.workspace_role(id) IS NOT NULL);
        CREATE POLICY workspace_rename ON knowledge_engine.workspaces FOR UPDATE
            TO ke_runtime USING (
                knowledge_engine.workspace_write_role(id, NULL) IN ('owner', 'admin')
            ) WITH CHECK (
                knowledge_engine.workspace_role(id) IN ('owner', 'admin')
            );
        CREATE POLICY membership_read ON knowledge_engine.workspace_memberships
            FOR SELECT TO ke_runtime
            USING (knowledge_engine.workspace_role(workspace_id) IS NOT NULL);
        """
    )
    member_write = _MEMBER_WRITE.format(target="user_id")
    member_remove = _MEMBER_WRITE.format(target="NULL")
    op.execute(
        f"""
        CREATE POLICY membership_add ON knowledge_engine.workspace_memberships
            FOR INSERT TO ke_runtime WITH CHECK ({member_write});
        CREATE POLICY membership_change ON knowledge_engine.workspace_memberships
            FOR UPDATE TO ke_runtime USING ({member_write}) WITH CHECK ({member_write});
        CREATE POLICY membership_remove ON knowledge_engine.workspace_memberships
            FOR DELETE TO ke_runtime USING ({member_remove});
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP POLICY membership_remove ON knowledge_engine.workspace_memberships;
        DROP POLICY membership_change ON knowledge_engine.workspace_memberships;
        DROP POLICY membership_add ON knowledge_engine.workspace_memberships;
        DROP POLICY membership_read ON knowledge_engine.workspace_memberships;
        DROP POLICY workspace_rename ON knowledge_engine.workspaces;
        DROP POLICY workspace_read ON knowledge_engine.workspaces;
        DROP TRIGGER workspace_membership_updated_at
            ON knowledge_engine.workspace_memberships;
        DROP TRIGGER workspace_updated_at ON knowledge_engine.workspaces;
        """
    )
    for signature, _ in reversed(_FUNCTIONS):
        op.execute(f"DROP FUNCTION knowledge_engine.{signature}")
    op.execute(
        """
        ALTER TABLE knowledge_engine.workspaces
            DROP CONSTRAINT workspace_owner_membership_fk;
        DROP TABLE knowledge_engine.workspace_memberships;
        DROP TABLE knowledge_engine.workspaces;
        """
    )
