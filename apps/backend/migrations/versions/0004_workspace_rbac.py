"""Apply the Phase 1.3 permission matrix to workspace database controls."""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _create_lock_function(*, permission_aware: bool) -> None:
    permission_argument = ", required_permission text" if permission_aware else ""
    initial_check = (
        """
            (required_permission IN (
                'workspace:update', 'members:manage', 'ownership:transfer'
            )) IS NOT TRUE
            OR NOT knowledge_engine.workspace_permission_allows(
                actor_role, required_permission
            )
        """
        if permission_aware
        else "actor_role IS NULL OR actor_role NOT IN ('owner', 'admin')"
    )
    final_check = (
        """
            actor_role := knowledge_engine.workspace_role(scope_id);
            IF NOT knowledge_engine.workspace_permission_allows(
                actor_role, required_permission
            ) THEN RETURN NULL; END IF;
            RETURN actor_role;
        """
        if permission_aware
        else "RETURN knowledge_engine.workspace_role(scope_id);"
    )
    op.execute(
        f"""
        CREATE FUNCTION knowledge_engine.workspace_write_role(
            scope_id uuid, target_id uuid{permission_argument}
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
            IF {initial_check} THEN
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

            {final_check}
        END;
        $$;
        """
    )
    signature = "uuid, uuid, text" if permission_aware else "uuid, uuid"
    _grant_runtime_function(f"workspace_write_role({signature})")


def _grant_runtime_function(signature: str) -> None:
    op.execute(f"REVOKE ALL ON FUNCTION knowledge_engine.{signature} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION knowledge_engine.{signature} TO ke_runtime")


def _replace_list_and_transfer(*, permission_aware: bool) -> None:
    read_check = (
        "AND knowledge_engine.workspace_permission_allows(m.role, 'workspace:read')"
        if permission_aware
        else ""
    )
    transfer_check = (
        """
            knowledge_engine.workspace_write_role(
                scope_id, new_owner_id, 'ownership:transfer'
            ) IS NULL
        """
        if permission_aware
        else """
            knowledge_engine.workspace_write_role(scope_id, new_owner_id)
                IS DISTINCT FROM 'owner'
        """
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION knowledge_engine.list_own_workspaces(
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
                {read_check}
            ORDER BY w.id
            LIMIT least(greatest(page_size, 1), 101)
        $$;

        CREATE OR REPLACE FUNCTION knowledge_engine.transfer_workspace_owner(
            scope_id uuid, new_owner_id uuid
        )
        RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE old_owner_id uuid;
        BEGIN
            IF new_owner_id IS NULL OR {transfer_check}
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
        """
    )


def _replace_policies(*, permission_aware: bool) -> None:
    if permission_aware:
        workspace_read = """
            knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(id), 'workspace:read'
            )
        """
        rename_old = """
            knowledge_engine.workspace_write_role(id, NULL, 'workspace:update')
                IS NOT NULL
        """
        rename_new = """
            knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(id), 'workspace:update'
            )
        """
        member_read = """
            knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(workspace_id), 'members:read'
            )
        """
        member_check = """
            knowledge_engine.workspace_member_role_allows(
                knowledge_engine.workspace_write_role(
                    workspace_id, {target}, 'members:manage'
                ),
                role
            )
        """
    else:
        workspace_read = "knowledge_engine.workspace_role(id) IS NOT NULL"
        rename_old = (
            "knowledge_engine.workspace_write_role(id, NULL) IN ('owner', 'admin')"
        )
        rename_new = "knowledge_engine.workspace_role(id) IN ('owner', 'admin')"
        member_read = "knowledge_engine.workspace_role(workspace_id) IS NOT NULL"
        member_check = """
            CASE knowledge_engine.workspace_write_role(workspace_id, {target})
                WHEN 'owner' THEN role IN ('admin', 'editor', 'viewer')
                WHEN 'admin' THEN role IN ('editor', 'viewer')
                ELSE false
            END
        """
    member_write = member_check.format(target="user_id")
    member_remove = member_check.format(target="NULL")
    op.execute(
        f"""
        ALTER POLICY workspace_read ON knowledge_engine.workspaces
            USING ({workspace_read});
        ALTER POLICY workspace_rename ON knowledge_engine.workspaces
            USING ({rename_old}) WITH CHECK ({rename_new});
        ALTER POLICY membership_read ON knowledge_engine.workspace_memberships
            USING ({member_read});
        ALTER POLICY membership_add ON knowledge_engine.workspace_memberships
            WITH CHECK ({member_write});
        ALTER POLICY membership_change ON knowledge_engine.workspace_memberships
            USING ({member_write}) WITH CHECK ({member_write});
        ALTER POLICY membership_remove ON knowledge_engine.workspace_memberships
            USING ({member_remove});
        """
    )


def upgrade() -> None:
    # Keep these literal permission identifiers frozen for this schema revision.
    op.execute(
        """
        CREATE FUNCTION knowledge_engine.workspace_permission_allows(
            actor_role text, permission_id text
        )
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp
        RETURN coalesce(
            CASE actor_role
                WHEN 'owner' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage', 'ownership:transfer'
                )
                WHEN 'admin' THEN permission_id IN (
                    'workspace:read', 'workspace:update', 'members:read',
                    'members:manage'
                )
                WHEN 'editor' THEN permission_id IN ('workspace:read', 'members:read')
                WHEN 'viewer' THEN permission_id IN ('workspace:read', 'members:read')
                ELSE false
            END,
            false
        );

        CREATE FUNCTION knowledge_engine.workspace_member_role_allows(
            actor_role text, target_role text
        )
        RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp
        RETURN knowledge_engine.workspace_permission_allows(
                actor_role, 'members:manage'
            )
            AND coalesce(
                CASE actor_role
                    WHEN 'owner' THEN target_role IN ('admin', 'editor', 'viewer')
                    WHEN 'admin' THEN target_role IN ('editor', 'viewer')
                    ELSE false
                END,
                false
            );
        """
    )
    _grant_runtime_function("workspace_permission_allows(text, text)")
    _grant_runtime_function("workspace_member_role_allows(text, text)")
    _create_lock_function(permission_aware=True)
    _replace_list_and_transfer(permission_aware=True)
    _replace_policies(permission_aware=True)
    op.execute("DROP FUNCTION knowledge_engine.workspace_write_role(uuid, uuid)")


def downgrade() -> None:
    _create_lock_function(permission_aware=False)
    _replace_list_and_transfer(permission_aware=False)
    _replace_policies(permission_aware=False)
    op.execute(
        """
        DROP FUNCTION knowledge_engine.workspace_write_role(uuid, uuid, text);
        DROP FUNCTION knowledge_engine.workspace_member_role_allows(text, text);
        DROP FUNCTION knowledge_engine.workspace_permission_allows(text, text);
        """
    )
