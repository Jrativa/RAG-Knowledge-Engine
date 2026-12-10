from collections.abc import Sequence
from datetime import UTC
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, Row, text

from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.service_accounts.credentials import generate_credential
from knowledge_engine.service_accounts.models import (
    IssuedServiceKey,
    ServiceAccount,
    ServiceAccountStatus,
    ServiceKey,
    ServiceScope,
)
from knowledge_engine.workspaces.authorization import Permission, has_permission
from knowledge_engine.workspaces.models import (
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceNotFound,
)
from knowledge_engine.workspaces.repository import (
    require_workspace_action,
    service_context_scopes,
    workspace_transaction,
)

_ACCOUNT_COLUMNS = (
    "id, workspace_id, created_by, created_by_integration_id, name, "
    "description, status, allowed_scopes, "
    "created_at, updated_at"
)
_KEY_COLUMNS = (
    "id, workspace_id, service_account_id, created_by, created_by_integration_id, "
    "scopes, created_at, expires_at, revoked_at"
)


def _account(row: Row[Any]) -> ServiceAccount:
    return ServiceAccount(
        id=row.id,
        workspace_id=row.workspace_id,
        created_by=row.created_by,
        created_by_integration_id=row.created_by_integration_id,
        name=row.name,
        description=row.description,
        status=row.status,
        allowed_scopes=tuple(sorted(row.allowed_scopes)),
        created_at=row.created_at.astimezone(UTC),
        updated_at=row.updated_at.astimezone(UTC),
    )


def _key(row: Row[Any]) -> ServiceKey:
    return ServiceKey(
        id=row.id,
        workspace_id=row.workspace_id,
        service_account_id=row.service_account_id,
        created_by=row.created_by,
        created_by_integration_id=row.created_by_integration_id,
        scopes=tuple(sorted(row.scopes)),
        created_at=row.created_at.astimezone(UTC),
        expires_at=row.expires_at.astimezone(UTC),
        revoked_at=row.revoked_at.astimezone(UTC) if row.revoked_at else None,
    )


def _find_account(
    connection: Connection, workspace_id: UUID, account_id: UUID, *, lock: bool = False
) -> ServiceAccount:
    query = (
        f"SELECT {_ACCOUNT_COLUMNS} FROM knowledge_engine.service_accounts "
        "WHERE workspace_id = :workspace AND id = :account"
    )
    if lock:
        query += " FOR NO KEY UPDATE"
    row = connection.execute(
        text(query), {"workspace": workspace_id, "account": account_id}
    ).one_or_none()
    if row is None:
        raise WorkspaceNotFound("Service account not found")
    return _account(row)


def _require_delegation(role: str, scopes: Sequence[ServiceScope]) -> None:
    if not all(has_permission(role, Permission(scope)) for scope in scopes):
        raise WorkspaceForbidden("Insufficient workspace permissions")


class ServiceAccounts:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def live_scopes(self, principal: ServicePrincipal) -> tuple[ServiceScope, ...]:
        with workspace_transaction(
            self.engine, principal, principal.workspace_id
        ) as conn:
            return service_context_scopes(conn, principal.workspace_id)

    def create(
        self,
        actor_id: UUID,
        workspace_id: UUID,
        name: str,
        description: str | None,
        allowed_scopes: list[ServiceScope],
    ) -> ServiceAccount:
        with workspace_transaction(self.engine, actor_id, workspace_id) as connection:
            role = require_workspace_action(
                connection, workspace_id, Permission.SERVICE_ACCOUNTS_MANAGE, write=True
            )
            _require_delegation(role, allowed_scopes)
            row = connection.execute(
                text(
                    "INSERT INTO knowledge_engine.service_accounts "
                    "(workspace_id, name, description, allowed_scopes) "
                    "VALUES (:workspace, :name, :description, :scopes) "
                    f"RETURNING {_ACCOUNT_COLUMNS}"
                ),
                {
                    "workspace": workspace_id,
                    "name": name,
                    "description": description,
                    "scopes": allowed_scopes,
                },
            ).one()
            return _account(row)

    def list_accounts(
        self, actor_id: UUID, workspace_id: UUID, after: UUID | None, size: int
    ) -> list[ServiceAccount]:
        with workspace_transaction(self.engine, actor_id, workspace_id) as connection:
            require_workspace_action(
                connection,
                workspace_id,
                Permission.SERVICE_ACCOUNTS_MANAGE,
                write=False,
            )
            rows = connection.execute(
                text(
                    f"SELECT {_ACCOUNT_COLUMNS} FROM knowledge_engine.service_accounts "
                    "WHERE workspace_id = :workspace "
                    "AND (CAST(:after AS uuid) IS NULL OR id > CAST(:after AS uuid)) "
                    "ORDER BY id LIMIT :size"
                ),
                {"workspace": workspace_id, "after": after, "size": size},
            )
            return [_account(row) for row in rows]

    def get(
        self, actor_id: UUID, workspace_id: UUID, account_id: UUID
    ) -> ServiceAccount:
        with workspace_transaction(self.engine, actor_id, workspace_id) as connection:
            require_workspace_action(
                connection,
                workspace_id,
                Permission.SERVICE_ACCOUNTS_MANAGE,
                write=False,
            )
            return _find_account(connection, workspace_id, account_id)

    def update(
        self,
        actor_id: UUID,
        workspace_id: UUID,
        account_id: UUID,
        *,
        name: str | None = None,
        description: str | None = None,
        set_description: bool = False,
        status: ServiceAccountStatus | None,
        allowed_scopes: list[ServiceScope] | None,
    ) -> ServiceAccount:
        with workspace_transaction(self.engine, actor_id, workspace_id) as connection:
            role = require_workspace_action(
                connection, workspace_id, Permission.SERVICE_ACCOUNTS_MANAGE, write=True
            )
            if allowed_scopes is not None:
                _require_delegation(role, allowed_scopes)
            account = _find_account(connection, workspace_id, account_id, lock=True)
            _require_delegation(role, account.allowed_scopes)
            row = connection.execute(
                text(
                    "UPDATE knowledge_engine.service_accounts "
                    "SET name = coalesce(:name, name), "
                    "description = CASE WHEN :set_description "
                    "THEN CAST(:description AS text) ELSE description END, "
                    "status = coalesce(:status, status), "
                    "allowed_scopes = coalesce(:scopes, allowed_scopes) "
                    "WHERE workspace_id = :workspace AND id = :account "
                    f"RETURNING {_ACCOUNT_COLUMNS}"
                ),
                {
                    "workspace": workspace_id,
                    "account": account_id,
                    "status": status,
                    "name": name,
                    "description": description,
                    "set_description": set_description,
                    "scopes": allowed_scopes,
                },
            ).one()
            return _account(row)

    def issue(
        self,
        actor_id: UUID,
        workspace_id: UUID,
        account_id: UUID,
        scopes: list[ServiceScope],
        expires_in_days: int,
    ) -> IssuedServiceKey:
        with workspace_transaction(self.engine, actor_id, workspace_id) as connection:
            role = require_workspace_action(
                connection, workspace_id, Permission.API_KEYS_MANAGE, write=True
            )
            _require_delegation(role, scopes)
            account = _find_account(connection, workspace_id, account_id, lock=True)
            if account.status != "active":
                raise WorkspaceConflict("Service account is suspended")
            if not set(scopes) <= set(account.allowed_scopes):
                raise WorkspaceForbidden(
                    "Key scopes exceed the service account ceiling"
                )
            credential = generate_credential()
            row = connection.execute(
                text(
                    "INSERT INTO knowledge_engine.service_account_keys "
                    "(id, workspace_id, service_account_id, scopes, digest, "
                    "expires_at) "
                    "VALUES (:id, :workspace, :account, :scopes, :digest, "
                    "pg_catalog.statement_timestamp() "
                    "+ pg_catalog.make_interval(hours => :hours)) "
                    f"RETURNING {_KEY_COLUMNS}"
                ),
                {
                    "id": credential.id,
                    "workspace": workspace_id,
                    "account": account_id,
                    "scopes": scopes,
                    "digest": credential.digest,
                    "hours": expires_in_days * 24,
                },
            ).one()
            key = _key(row)
        return IssuedServiceKey(key, credential.raw)

    def list_keys(
        self,
        actor_id: UUID,
        workspace_id: UUID,
        account_id: UUID,
        after: UUID | None,
        size: int,
    ) -> list[ServiceKey]:
        with workspace_transaction(self.engine, actor_id, workspace_id) as connection:
            require_workspace_action(
                connection, workspace_id, Permission.API_KEYS_MANAGE, write=False
            )
            _find_account(connection, workspace_id, account_id)
            rows = connection.execute(
                text(
                    f"SELECT {_KEY_COLUMNS} FROM knowledge_engine.service_account_keys "
                    "WHERE workspace_id = :workspace AND service_account_id = :account "
                    "AND (CAST(:after AS uuid) IS NULL OR id > CAST(:after AS uuid)) "
                    "ORDER BY id LIMIT :size"
                ),
                {
                    "workspace": workspace_id,
                    "account": account_id,
                    "after": after,
                    "size": size,
                },
            )
            return [_key(row) for row in rows]

    def revoke(
        self, actor_id: UUID, workspace_id: UUID, account_id: UUID, key_id: UUID
    ) -> None:
        with workspace_transaction(self.engine, actor_id, workspace_id) as connection:
            role = require_workspace_action(
                connection, workspace_id, Permission.API_KEYS_MANAGE, write=True
            )
            _find_account(connection, workspace_id, account_id, lock=True)
            params = {"workspace": workspace_id, "account": account_id, "id": key_id}
            row = connection.execute(
                text(
                    "SELECT scopes, revoked_at "
                    "FROM knowledge_engine.service_account_keys "
                    "WHERE workspace_id = :workspace AND service_account_id = :account "
                    "AND id = :id"
                ),
                params,
            ).one_or_none()
            if row is None:
                raise WorkspaceNotFound("API key not found")
            _require_delegation(role, row.scopes)
            if row.revoked_at is None:
                revoked = connection.scalar(
                    text(
                        "UPDATE knowledge_engine.service_account_keys "
                        "SET revoked_at = pg_catalog.statement_timestamp() "
                        "WHERE workspace_id = :workspace "
                        "AND service_account_id = :account AND id = :id RETURNING id"
                    ),
                    params,
                )
                if revoked is None:
                    raise WorkspaceForbidden("Insufficient workspace permissions")
