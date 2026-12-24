from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from typing import Any
from uuid import UUID

from psycopg.errors import UniqueViolation
from sqlalchemy import Connection, Engine, Row, text
from sqlalchemy.exc import IntegrityError

from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.service_accounts.models import (
    InvalidServiceCredential,
    ServiceScope,
)
from knowledge_engine.workspaces.authorization import (
    Permission,
    has_permission,
    permits_membership_change,
)
from knowledge_engine.workspaces.models import (
    MemberRole,
    Membership,
    Workspace,
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceNotFound,
    WorkspaceType,
)

_WORKSPACE_COLUMNS = (
    "id, name, type, status, owner_user_id, owner_integration_id, "
    "created_at, updated_at"
)
_MEMBERSHIP_COLUMNS = "workspace_id, user_id, role, created_at, updated_at"


def _workspace(row: Row[Any]) -> Workspace:
    return Workspace(
        id=row.id,
        name=row.name,
        type=row.type,
        status=row.status,
        owner_user_id=row.owner_user_id,
        owner_integration_id=row.owner_integration_id,
        created_at=row.created_at.astimezone(UTC),
        updated_at=row.updated_at.astimezone(UTC),
    )


def _membership(row: Row[Any]) -> Membership:
    return Membership(
        workspace_id=row.workspace_id,
        user_id=row.user_id,
        role=row.role,
        created_at=row.created_at.astimezone(UTC),
        updated_at=row.updated_at.astimezone(UTC),
    )


type WorkspaceActor = UUID | ServicePrincipal
"""A verified human user ID or a workspace-bound service principal."""


@contextmanager
def workspace_transaction(
    engine: Engine, actor_id: WorkspaceActor, scope_id: UUID | None = None
) -> Iterator[Connection]:
    if isinstance(actor_id, ServicePrincipal):
        actor, service_account, service_key = "", str(actor_id.id), str(actor_id.key_id)
    else:
        actor, service_account, service_key = str(actor_id), "", ""
    with (
        engine.connect().execution_options(
            isolation_level="READ COMMITTED"
        ) as connection,
        connection.begin(),
    ):
        connection.execute(
            text(
                """
                SELECT pg_catalog.set_config('ke.actor_id', :actor, true),
                       pg_catalog.set_config('ke.service_account_id', :account, true),
                       pg_catalog.set_config('ke.service_key_id', :key, true),
                       pg_catalog.set_config('ke.workspace_id', :scope, true)
                """
            ),
            {
                "actor": actor,
                "account": service_account,
                "key": service_key,
                "scope": str(scope_id) if scope_id else "",
            },
        )
        yield connection


def _get_workspace(connection: Connection, scope_id: UUID) -> Workspace:
    row = connection.execute(
        text(
            f"SELECT {_WORKSPACE_COLUMNS} FROM knowledge_engine.workspaces "
            "WHERE id = :id"
        ),
        {"id": scope_id},
    ).one_or_none()
    if row is None:
        raise WorkspaceNotFound("Workspace not found")
    return _workspace(row)


def _get_membership(
    connection: Connection, scope_id: UUID, user_id: UUID
) -> Membership | None:
    row = connection.execute(
        text(
            f"SELECT {_MEMBERSHIP_COLUMNS} FROM knowledge_engine.workspace_memberships "
            "WHERE workspace_id = :id AND user_id = :user_id"
        ),
        {"id": scope_id, "user_id": user_id},
    ).one_or_none()
    return _membership(row) if row is not None else None


def _write_role(
    connection: Connection,
    scope_id: UUID,
    permission: Permission,
    target_id: UUID | None,
) -> str | None:
    role = connection.scalar(
        text("SELECT knowledge_engine.workspace_write_role(:id, :target, :permission)"),
        {"id": scope_id, "target": target_id, "permission": permission.value},
    )
    return role if isinstance(role, str) else None


def _read_role(connection: Connection, scope_id: UUID) -> str | None:
    role = connection.scalar(
        text("SELECT knowledge_engine.workspace_role(:id)"), {"id": scope_id}
    )
    return role if isinstance(role, str) else None


def _require_permission(role: str | None, permission: Permission) -> str:
    if role is None or not has_permission(role, Permission.WORKSPACE_READ):
        raise WorkspaceNotFound("Workspace not found")
    if not has_permission(role, permission):
        raise WorkspaceForbidden("Insufficient workspace permissions")
    return role


def _require_membership_change(
    actor_role: str,
    *,
    current_role: str | None = None,
    proposed_role: str | None = None,
) -> None:
    if not permits_membership_change(
        actor_role, current_role=current_role, proposed_role=proposed_role
    ):
        raise WorkspaceForbidden("Insufficient workspace permissions")


def _start_mutation(
    connection: Connection,
    scope_id: UUID,
    permission: Permission,
    target_id: UUID | None = None,
    *,
    organization_only: bool = False,
    proposed_role: MemberRole | None = None,
) -> tuple[Workspace, str]:
    workspace = _get_workspace(connection, scope_id)
    if organization_only:
        _require_organization(workspace)
    role = _require_permission(_read_role(connection, scope_id), permission)
    if proposed_role is not None:
        _require_membership_change(role, proposed_role=proposed_role)

    locked_role = _write_role(connection, scope_id, permission, target_id)
    workspace = _get_workspace(connection, scope_id)
    role = _require_permission(
        _read_role(connection, scope_id) if locked_role is None else locked_role,
        permission,
    )
    if proposed_role is not None:
        _require_membership_change(role, proposed_role=proposed_role)
    if locked_role is None:
        if target_id is not None and workspace.status == "active":
            raise WorkspaceNotFound("Member not found")
        raise WorkspaceForbidden("Insufficient workspace permissions")
    return workspace, role


def _require_organization(workspace: Workspace) -> None:
    if workspace.type != "organization":
        raise WorkspaceConflict("Personal workspace membership is fixed")


def require_workspace_action(
    connection: Connection, scope_id: UUID, permission: Permission, *, write: bool
) -> str:
    if write:
        return _start_mutation(connection, scope_id, permission)[1]
    _get_workspace(connection, scope_id)
    return _require_permission(_read_role(connection, scope_id), permission)


def service_context_scopes(
    connection: Connection, scope_id: UUID
) -> tuple[ServiceScope, ...]:
    scopes = connection.scalar(
        text("SELECT knowledge_engine.service_context_scopes(:id)"), {"id": scope_id}
    )
    if scopes is None:
        raise InvalidServiceCredential
    return tuple(scopes)


def require_service_scope(
    connection: Connection, scope_id: UUID, required_scope: Permission
) -> None:
    if required_scope.value not in service_context_scopes(connection, scope_id):
        raise WorkspaceForbidden("Insufficient workspace permissions")


def authorize_service(
    engine: Engine, principal: ServicePrincipal, scope_id: UUID, *scopes: Permission
) -> None:
    """Reject a service key that lacks any scope before costly provider calls.

    PostgreSQL enforces the same scopes again when the protected rows are read.
    """
    if scope_id != principal.workspace_id:
        raise WorkspaceNotFound("Workspace not found")
    with workspace_transaction(engine, principal, scope_id) as connection:
        granted = service_context_scopes(connection, scope_id)
    if any(scope.value not in granted for scope in scopes):
        raise WorkspaceForbidden("Insufficient workspace permissions")


class Workspaces:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(self, actor_id: UUID, name: str, type: WorkspaceType) -> Workspace:
        with workspace_transaction(self.engine, actor_id) as connection:
            row = connection.execute(
                text(
                    f"SELECT {_WORKSPACE_COLUMNS} "
                    "FROM knowledge_engine.create_owned_workspace(:name, :type)"
                ),
                {"name": name, "type": type},
            ).one_or_none()
            if row is None:
                raise WorkspaceForbidden("Insufficient workspace permissions")
            return _workspace(row)

    def list_own(
        self, actor_id: UUID | ServicePrincipal, after: UUID | None, size: int
    ) -> list[Workspace]:
        if isinstance(actor_id, ServicePrincipal):
            workspace = self.get(actor_id, actor_id.workspace_id)
            return [workspace] if after is None or workspace.id > after else []
        with workspace_transaction(self.engine, actor_id) as connection:
            rows = connection.execute(
                text(
                    f"SELECT {_WORKSPACE_COLUMNS} "
                    "FROM knowledge_engine.list_own_workspaces(:after, :size) "
                    "ORDER BY id"
                ),
                {"after": after, "size": size},
            )
            return [_workspace(row) for row in rows]

    def get(self, actor_id: UUID | ServicePrincipal, scope_id: UUID) -> Workspace:
        if isinstance(actor_id, ServicePrincipal):
            if scope_id != actor_id.workspace_id:
                raise WorkspaceNotFound("Workspace not found")
            with workspace_transaction(self.engine, actor_id, scope_id) as connection:
                require_service_scope(connection, scope_id, Permission.WORKSPACE_READ)
                try:
                    return _get_workspace(connection, scope_id)
                except WorkspaceNotFound:
                    require_service_scope(
                        connection, scope_id, Permission.WORKSPACE_READ
                    )
                    raise
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            workspace = _get_workspace(connection, scope_id)
            _require_permission(
                _read_role(connection, scope_id), Permission.WORKSPACE_READ
            )
            return workspace

    def rename(self, actor_id: UUID, scope_id: UUID, name: str) -> Workspace:
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            _start_mutation(connection, scope_id, Permission.WORKSPACE_UPDATE)
            return _workspace(
                connection.execute(
                    text(
                        "UPDATE knowledge_engine.workspaces SET name = :name "
                        f"WHERE id = :id RETURNING {_WORKSPACE_COLUMNS}"
                    ),
                    {"id": scope_id, "name": name},
                ).one()
            )

    def list_members(
        self,
        actor_id: UUID | ServicePrincipal,
        scope_id: UUID,
        after: UUID | None,
        size: int,
    ) -> list[Membership]:
        if isinstance(actor_id, ServicePrincipal) and scope_id != actor_id.workspace_id:
            raise WorkspaceNotFound("Workspace not found")
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            if isinstance(actor_id, ServicePrincipal):
                require_service_scope(connection, scope_id, Permission.MEMBERS_READ)
            else:
                _get_workspace(connection, scope_id)
                _require_permission(
                    _read_role(connection, scope_id), Permission.MEMBERS_READ
                )
            rows = connection.execute(
                text(
                    f"SELECT {_MEMBERSHIP_COLUMNS} "
                    "FROM knowledge_engine.workspace_memberships "
                    "WHERE workspace_id = :id "
                    "AND (CAST(:after AS uuid) IS NULL "
                    "OR user_id > CAST(:after AS uuid)) "
                    "ORDER BY user_id LIMIT :size"
                ),
                {"id": scope_id, "after": after, "size": size},
            )
            members = [_membership(row) for row in rows]
            if not members and isinstance(actor_id, ServicePrincipal):
                require_service_scope(connection, scope_id, Permission.MEMBERS_READ)
            return members

    def add_member(
        self, actor_id: UUID, scope_id: UUID, user_id: UUID, role: MemberRole
    ) -> Membership:
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            workspace, _ = _start_mutation(
                connection,
                scope_id,
                Permission.MEMBERS_MANAGE,
                user_id,
                organization_only=True,
                proposed_role=role,
            )
            try:
                row = connection.execute(
                    text(
                        "INSERT INTO knowledge_engine.workspace_memberships "
                        "(workspace_id, workspace_type, user_id, role) "
                        "VALUES (:id, :type, :user_id, :role) "
                        f"RETURNING {_MEMBERSHIP_COLUMNS}"
                    ),
                    {
                        "id": scope_id,
                        "type": workspace.type,
                        "user_id": user_id,
                        "role": role,
                    },
                ).one()
            except IntegrityError as error:
                if isinstance(error.orig, UniqueViolation):
                    raise WorkspaceConflict(
                        "User is already a workspace member"
                    ) from None
                raise
            return _membership(row)

    def change_role(
        self, actor_id: UUID, scope_id: UUID, user_id: UUID, role: MemberRole
    ) -> Membership:
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            self._membership_mutation(connection, scope_id, user_id, proposed_role=role)
            row = connection.execute(
                text(
                    "UPDATE knowledge_engine.workspace_memberships SET role = :role "
                    "WHERE workspace_id = :id AND user_id = :user_id "
                    f"RETURNING {_MEMBERSHIP_COLUMNS}"
                ),
                {"id": scope_id, "user_id": user_id, "role": role},
            ).one()
            return _membership(row)

    def remove_member(self, actor_id: UUID, scope_id: UUID, user_id: UUID) -> None:
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            self._membership_mutation(connection, scope_id, user_id)
            connection.execute(
                text(
                    "DELETE FROM knowledge_engine.workspace_memberships "
                    "WHERE workspace_id = :id AND user_id = :user_id"
                ),
                {"id": scope_id, "user_id": user_id},
            )

    def transfer(self, actor_id: UUID, scope_id: UUID, user_id: UUID) -> Workspace:
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            workspace = _get_workspace(connection, scope_id)
            _require_permission(
                _read_role(connection, scope_id), Permission.OWNERSHIP_TRANSFER
            )
            _require_organization(workspace)
            if (
                connection.scalar(
                    text(
                        "SELECT knowledge_engine.transfer_workspace_owner(:id, "
                        ":user_id)"
                    ),
                    {"id": scope_id, "user_id": user_id},
                )
                is not True
            ):
                _get_workspace(connection, scope_id)
                _require_permission(
                    _read_role(connection, scope_id), Permission.OWNERSHIP_TRANSFER
                )
                raise WorkspaceConflict(
                    "Transfer requires another active workspace member"
                )
            return _get_workspace(connection, scope_id)

    def _membership_mutation(
        self,
        connection: Connection,
        scope_id: UUID,
        user_id: UUID,
        *,
        proposed_role: MemberRole | None = None,
    ) -> None:
        _, actor_role = _start_mutation(
            connection,
            scope_id,
            Permission.MEMBERS_MANAGE,
            user_id if proposed_role is not None else None,
            organization_only=True,
            proposed_role=proposed_role,
        )
        member = _get_membership(connection, scope_id, user_id)
        if member is None:
            raise WorkspaceNotFound("Member not found")
        _require_membership_change(
            actor_role, current_role=member.role, proposed_role=proposed_role
        )
