import base64
import binascii
import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from sqlalchemy import Engine, text

from knowledge_engine.identity.principal import ServicePrincipal

RESERVED_PREFIX = "ke_sa_"
_PREFIX = "ke_sa_v1_"
_SECRET_BYTES = 32
_DIGEST_DOMAIN = b"knowledge-engine:service-api-key:v1\x00"
_DUMMY_DIGEST = bytes(hashlib.sha256().digest_size)


@dataclass(frozen=True, slots=True)
class GeneratedCredential:
    id: UUID
    digest: bytes = field(repr=False)
    raw: str = field(repr=False)


def _digest(key_id: UUID, secret: bytes) -> bytes:
    return hashlib.sha256(_DIGEST_DOMAIN + key_id.bytes + secret).digest()


def _encode(secret: bytes) -> str:
    return base64.urlsafe_b64encode(secret).rstrip(b"=").decode("ascii")


def generate_credential() -> GeneratedCredential:
    key_id = uuid4()
    secret = secrets.token_bytes(_SECRET_BYTES)
    return GeneratedCredential(
        key_id, _digest(key_id, secret), f"{_PREFIX}{key_id}.{_encode(secret)}"
    )


def credential_digest(credential: str) -> tuple[UUID, bytes] | None:
    if (
        not credential.startswith(_PREFIX)
        or len(credential) != len(_PREFIX) + 36 + 1 + 43
    ):
        return None
    public_id, _, suffix = credential[len(_PREFIX) :].partition(".")
    try:
        key_id = UUID(public_id)
        secret = base64.b64decode(suffix + "=", altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        return None
    if (
        str(key_id) != public_id
        or len(secret) != _SECRET_BYTES
        or _encode(secret) != suffix
    ):
        return None
    return key_id, _digest(key_id, secret)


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
        _DUMMY_DIGEST if candidate is None else bytes(candidate.digest),
    )
    if candidate is None or not matches:
        return None
    return ServicePrincipal(
        id=candidate.account_id,
        workspace_id=candidate.workspace_id,
        key_id=key_id,
    )
