import hmac
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from sqlalchemy import Engine, text

from knowledge_engine.identity.opaque_credentials import (
    DUMMY_DIGEST,
    GeneratedCredential,
    generate_opaque_credential,
    opaque_digest,
    parse_opaque_credential,
)

type ProvisioningScope = Literal["workspaces:provision", "bootstrap_keys:manage"]
SCOPES = ("workspaces:provision", "bootstrap_keys:manage")
RESERVED_PREFIX = "ke_pi_"
_PREFIX = "ke_pi_v1_"
_DOMAIN = b"knowledge-engine:provisioning-key:v1\x00"


@dataclass(frozen=True, slots=True)
class ProvisioningCredential:
    id: UUID
    secret: bytes = field(repr=False)


def generate_provisioning_credential() -> GeneratedCredential:
    return generate_opaque_credential(_PREFIX, _DOMAIN)


def verify_provisioning_credential(
    engine: Engine, credential: str
) -> ProvisioningCredential | None:
    parsed = parse_opaque_credential(credential, _PREFIX)
    if parsed is None:
        return None
    public_id, secret = parsed
    with engine.connect() as conn:
        digest = conn.scalar(
            text("SELECT digest FROM knowledge_engine.provisioning_candidate(:id)"),
            {"id": public_id},
        )
    submitted = opaque_digest(_DOMAIN, public_id, secret)
    matches = hmac.compare_digest(
        submitted, DUMMY_DIGEST if digest is None else bytes(digest)
    )
    return (
        ProvisioningCredential(public_id, secret)
        if digest is not None and matches
        else None
    )
