import base64
import hashlib
import secrets
from dataclasses import dataclass, field
from uuid import UUID, uuid4

_SECRET_BYTES = 32
DUMMY_DIGEST = bytes(hashlib.sha256().digest_size)


@dataclass(frozen=True, slots=True)
class GeneratedCredential:
    id: UUID
    digest: bytes = field(repr=False)
    raw: str = field(repr=False)


def opaque_digest(domain: bytes, public_id: UUID, secret: bytes) -> bytes:
    return hashlib.sha256(domain + public_id.bytes + secret).digest()


def _encode(secret: bytes) -> str:
    return base64.urlsafe_b64encode(secret).rstrip(b"=").decode("ascii")


def generate_opaque_credential(prefix: str, domain: bytes) -> GeneratedCredential:
    public_id = uuid4()
    secret = secrets.token_bytes(_SECRET_BYTES)
    return GeneratedCredential(
        public_id,
        opaque_digest(domain, public_id, secret),
        f"{prefix}{public_id}.{_encode(secret)}",
    )


def parse_opaque_credential(credential: str, prefix: str) -> tuple[UUID, bytes] | None:
    if (
        not credential.startswith(prefix)
        or len(credential) != len(prefix) + 36 + 1 + 43
    ):
        return None
    public_id, _, suffix = credential[len(prefix) :].partition(".")
    try:
        key_id = UUID(public_id)
        secret = base64.b64decode(suffix + "=", altchars=b"-_", validate=True)
    except ValueError:
        return None
    if (
        str(key_id) != public_id
        or len(secret) != _SECRET_BYTES
        or _encode(secret) != suffix
    ):
        return None
    return key_id, secret
