from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

type ServiceScope = Literal[
    "workspace:read",
    "members:read",
    "knowledge_bases:read",
    "knowledge_bases:write",
    "retrieval:query",
    "documents:read",
    "documents:write",
    "evaluations:read",
    "evaluations:write",
]
type ServiceAccountStatus = Literal["active", "suspended"]


@dataclass(frozen=True, slots=True)
class ServiceAccount:
    id: UUID
    workspace_id: UUID
    created_by: UUID | None
    name: str
    description: str | None
    status: ServiceAccountStatus
    allowed_scopes: tuple[ServiceScope, ...]
    created_at: datetime
    updated_at: datetime
    created_by_integration_id: UUID | None = field(
        default=None, metadata={"exclude_if": lambda value: value is None}
    )


@dataclass(frozen=True, slots=True)
class ServiceKey:
    id: UUID
    workspace_id: UUID
    service_account_id: UUID
    created_by: UUID | None
    scopes: tuple[ServiceScope, ...]
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    created_by_integration_id: UUID | None = field(
        default=None, metadata={"exclude_if": lambda value: value is None}
    )


@dataclass(frozen=True, slots=True)
class IssuedServiceKey:
    key: ServiceKey
    api_key: str = field(repr=False)


class InvalidServiceCredential(Exception):
    """A machine credential could not be authenticated or is no longer live."""
