from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from typing import Any, Literal
from uuid import UUID

from psycopg.errors import UniqueViolation
from sqlalchemy import Connection, Engine, Row, text
from sqlalchemy.exc import IntegrityError

from knowledge_engine.workspaces.models import (
    MemberRole,
    Membership,
    Workspace,
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceNotFound,
    WorkspaceRole,
    WorkspaceType,
)

_WORKSPACE_COLUMNS = "id, name, type, status, owner_user_id, created_at, updated_at"
_MEMBERSHIP_COLUMNS = "workspace_id, user_id, role, created_at, updated_at"


def _workspace(row: Row[Any]) -> Workspace:
    return Workspace(
        id=row.id,
        name=row.name,
        type=row.type,
        status=row.status,
        owner_user_id=row.owner_user_id,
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


@contextmanager
def workspace_transaction(
    engine: Engine, actor_id: UUID, scope_id: UUID | None = None
) -> Iterator[Connection]:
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
                       pg_catalog.set_config('ke.workspace_id', :scope, true)
                """
            ),
            {"actor": str(actor_id), "scope": str(scope_id) if scope_id else ""},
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
    connection: Connection, scope_id: UUID, target_id: UUID | None = None
) -> object:
    return connection.scalar(
        text("SELECT knowledge_engine.workspace_write_role(:id, :target)"),
        {"id": scope_id, "target": target_id},
    )


def _read_role(connection: Connection, scope_id: UUID) -> object:
    return connection.scalar(
        text("SELECT knowledge_engine.workspace_role(:id)"), {"id": scope_id}
    )


def _start_mutation(
    connection: Connection,
    scope_id: UUID,
    target_id: UUID | None = None,
    *,
    organization_only: bool = False,
) -> tuple[Workspace, Literal["owner", "admin"]]:
    workspace = _get_workspace(connection, scope_id)
    if organization_only:
        _require_organization(workspace)
    role = _write_role(connection, scope_id, target_id)
    workspace = _get_workspace(connection, scope_id)
    if role == "owner":
        return workspace, "owner"
    if role == "admin":
        return workspace, "admin"
    if (
        target_id is not None
        and workspace.status == "active"
        and _read_role(connection, scope_id) in ("owner", "admin")
    ):
        raise WorkspaceNotFound("Member not found")
    raise WorkspaceForbidden("Insufficient workspace permissions")


def _require_manageable_role(
    actor_role: Literal["owner", "admin"], target_role: WorkspaceRole
) -> None:
    if target_role == "owner" or (actor_role == "admin" and target_role == "admin"):
        raise WorkspaceForbidden("Insufficient workspace permissions")


def _require_organization(workspace: Workspace) -> None:
    if workspace.type != "organization":
        raise WorkspaceConflict("Personal workspace membership is fixed")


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
        self, actor_id: UUID, after: UUID | None, size: int
    ) -> list[Workspace]:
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

    def get(self, actor_id: UUID, scope_id: UUID) -> Workspace:
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            return _get_workspace(connection, scope_id)

    def rename(self, actor_id: UUID, scope_id: UUID, name: str) -> Workspace:
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            _start_mutation(connection, scope_id)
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
        self, actor_id: UUID, scope_id: UUID, after: UUID | None, size: int
    ) -> list[Membership]:
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            _get_workspace(connection, scope_id)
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
            return [_membership(row) for row in rows]

    def add_member(
        self, actor_id: UUID, scope_id: UUID, user_id: UUID, role: MemberRole
    ) -> Membership:
        with workspace_transaction(self.engine, actor_id, scope_id) as connection:
            workspace, actor_role = _start_mutation(
                connection, scope_id, user_id, organization_only=True
            )
            _require_manageable_role(actor_role, role)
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
            actor_role = self._membership_mutation(
                connection, scope_id, user_id, require_active_target=True
            )
            _require_manageable_role(actor_role, role)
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
            self._membership_mutation(
                connection, scope_id, user_id, require_active_target=False
            )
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
            if _read_role(connection, scope_id) != "owner":
                raise WorkspaceForbidden("Insufficient workspace permissions")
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
                if _read_role(connection, scope_id) != "owner":
                    raise WorkspaceForbidden("Insufficient workspace permissions")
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
        require_active_target: bool,
    ) -> Literal["owner", "admin"]:
        _, actor_role = _start_mutation(
            connection,
            scope_id,
            user_id if require_active_target else None,
            organization_only=True,
        )
        member = _get_membership(connection, scope_id, user_id)
        if member is None:
            raise WorkspaceNotFound("Member not found")
        _require_manageable_role(actor_role, member.role)
        return actor_role
