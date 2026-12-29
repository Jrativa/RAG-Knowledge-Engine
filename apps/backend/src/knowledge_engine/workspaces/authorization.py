from enum import StrEnum
from typing import Final


class Permission(StrEnum):
    WORKSPACE_READ = "workspace:read"
    WORKSPACE_UPDATE = "workspace:update"
    MEMBERS_READ = "members:read"
    MEMBERS_MANAGE = "members:manage"
    OWNERSHIP_TRANSFER = "ownership:transfer"
    SERVICE_ACCOUNTS_MANAGE = "service_accounts:manage"
    API_KEYS_MANAGE = "api_keys:manage"
    KNOWLEDGE_BASES_READ = "knowledge_bases:read"
    KNOWLEDGE_BASES_CREATE = "knowledge_bases:create"
    KNOWLEDGE_BASES_UPDATE = "knowledge_bases:update"
    KNOWLEDGE_BASES_DELETE = "knowledge_bases:delete"
    # Create and configure, never delete. Editors and above hold it so that
    # admins can delegate it to service keys; human routes check the finer
    # create and update permissions.
    KNOWLEDGE_BASES_WRITE = "knowledge_bases:write"
    RETRIEVAL_QUERY = "retrieval:query"
    DOCUMENTS_READ = "documents:read"
    DOCUMENTS_WRITE = "documents:write"
    EVALUATIONS_READ = "evaluations:read"
    EVALUATIONS_WRITE = "evaluations:write"


_READ_PERMISSIONS = frozenset(
    {
        Permission.WORKSPACE_READ,
        Permission.MEMBERS_READ,
        Permission.KNOWLEDGE_BASES_READ,
        Permission.RETRIEVAL_QUERY,
        Permission.DOCUMENTS_READ,
        Permission.EVALUATIONS_READ,
    }
)
_EDITOR_PERMISSIONS = _READ_PERMISSIONS | {
    Permission.KNOWLEDGE_BASES_CREATE,
    Permission.KNOWLEDGE_BASES_UPDATE,
    Permission.KNOWLEDGE_BASES_WRITE,
    Permission.DOCUMENTS_WRITE,
    Permission.EVALUATIONS_WRITE,
}
_ADMIN_PERMISSIONS = _EDITOR_PERMISSIONS | {
    Permission.WORKSPACE_UPDATE,
    Permission.MEMBERS_MANAGE,
    Permission.SERVICE_ACCOUNTS_MANAGE,
    Permission.API_KEYS_MANAGE,
    Permission.KNOWLEDGE_BASES_DELETE,
}
_ROLE_PERMISSIONS: Final[dict[str, frozenset[Permission]]] = {
    "owner": _ADMIN_PERMISSIONS | {Permission.OWNERSHIP_TRANSFER},
    "admin": _ADMIN_PERMISSIONS,
    "editor": _EDITOR_PERMISSIONS,
    "viewer": _READ_PERMISSIONS,
}
_MANAGEABLE_TARGET_ROLES: Final[dict[str, frozenset[str]]] = {
    "owner": frozenset({"admin", "editor", "viewer"}),
    "admin": frozenset({"editor", "viewer"}),
}


def has_permission(role: str | None, permission: Permission) -> bool:
    return role is not None and permission in _ROLE_PERMISSIONS.get(role, frozenset())


def permits_membership_change(
    actor_role: str | None,
    *,
    current_role: str | None = None,
    proposed_role: str | None = None,
) -> bool:
    """Require each supplied role to be manageable by the actor."""
    if actor_role is None or not has_permission(actor_role, Permission.MEMBERS_MANAGE):
        return False
    target_roles = _MANAGEABLE_TARGET_ROLES.get(actor_role, frozenset())
    roles_to_check = [
        role for role in (current_role, proposed_role) if role is not None
    ]
    return bool(roles_to_check) and all(role in target_roles for role in roles_to_check)
