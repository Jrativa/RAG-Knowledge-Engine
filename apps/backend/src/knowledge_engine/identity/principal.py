from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class VerifiedHuman:
    issuer: str
    subject: str
    email: str | None = None
    display_name: str | None = None


@dataclass(frozen=True, slots=True)
class HumanPrincipal:
    id: UUID
    email: str | None
    display_name: str | None


@dataclass(frozen=True, slots=True)
class ServicePrincipal:
    id: UUID
    workspace_id: UUID
    key_id: UUID


type Principal = HumanPrincipal | ServicePrincipal
