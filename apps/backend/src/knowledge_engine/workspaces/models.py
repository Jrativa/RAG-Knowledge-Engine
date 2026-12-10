from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

type WorkspaceType = Literal["personal", "organization"]
type WorkspaceStatus = Literal["active", "archived"]
type MemberRole = Literal["admin", "editor", "viewer"]
type WorkspaceRole = Literal["owner", "admin", "editor", "viewer"]


@dataclass(frozen=True, slots=True)
class Workspace:
    id: UUID
    name: str
    type: WorkspaceType
    status: WorkspaceStatus
    owner_user_id: UUID | None
    created_at: datetime
    updated_at: datetime
    owner_integration_id: UUID | None = field(
        default=None, metadata={"exclude_if": lambda value: value is None}
    )


@dataclass(frozen=True, slots=True)
class Membership:
    workspace_id: UUID
    user_id: UUID
    role: WorkspaceRole
    created_at: datetime
    updated_at: datetime


class WorkspaceNotFound(Exception):
    """The requested workspace or member is unavailable to the actor."""


class WorkspaceForbidden(Exception):
    """The active member lacks permission to make this change."""


class WorkspaceConflict(Exception):
    """The requested change is inconsistent with workspace invariants."""
