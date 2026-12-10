import hmac
from uuid import UUID

from sqlalchemy import Engine, text

from knowledge_engine.identity.opaque_credentials import (
    DUMMY_DIGEST,
    GeneratedCredential,
    generate_opaque_credential,
    opaque_digest,
    parse_opaque_credential,
)
from knowledge_engine.identity.principal import ServicePrincipal

RESERVED_PREFIX = "ke_sa_"
_PREFIX = "ke_sa_v1_"
_DIGEST_DOMAIN = b"knowledge-engine:service-api-key:v1\x00"


def generate_credential() -> GeneratedCredential:
    return generate_opaque_credential(_PREFIX, _DIGEST_DOMAIN)


def credential_digest(credential: str) -> tuple[UUID, bytes] | None:
    parsed = parse_opaque_credential(credential, _PREFIX)
    if parsed is None:
        return None
    key_id, secret = parsed
    return key_id, opaque_digest(_DIGEST_DOMAIN, key_id, secret)


def resolve_service(engine: Engine, credential: str) -> ServicePrincipal | None:
    parsed = credential_digest(credential)
    if parsed is None:
        return None
    key_id, submitted_digest = parsed
    with engine.connect() as connection:
        candidate = connection.execute(
            text(
                "SELECT digest, account_id, workspace_id "
                "FROM knowledge_engine.service_key_candidate(:id)"
            ),
            {"id": key_id},
        ).one_or_none()
    matches = hmac.compare_digest(
        submitted_digest,
        DUMMY_DIGEST if candidate is None else bytes(candidate.digest),
    )
    if candidate is None or not matches:
        return None
    return ServicePrincipal(
        id=candidate.account_id,
        workspace_id=candidate.workspace_id,
        key_id=key_id,
    )
