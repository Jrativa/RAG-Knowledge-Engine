from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.tokens import AccessTokenVerifier
from knowledge_engine.main import create_app
from knowledge_engine.service_accounts.credentials import (
    credential_digest,
    generate_credential,
)


def test_versioned_credentials_are_canonical_and_bound_to_the_public_id() -> None:
    first = generate_credential()
    second = generate_credential()
    assert credential_digest(first.raw) == (first.id, first.digest)
    assert first.digest != second.digest
    prefix, _, suffix = first.raw.partition(".")
    rebound = credential_digest(f"ke_sa_v1_{uuid4()}.{suffix}")
    assert rebound is not None
    assert rebound[1] != first.digest
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    non_canonical = alphabet[alphabet.index(suffix[-1]) + 1]
    for value in (
        f"{prefix}.{suffix[:-1]}{non_canonical}",
        first.raw + "=",
        first.raw + "\n",
        f"{prefix.upper()}.{suffix}",
        f"ke_sa_v1_{{{first.id}}}.{suffix}",
        first.raw.replace("ke_sa_v1_", "ke_sa_v2_"),
    ):
        assert credential_digest(value) is None
    if first.raw in repr(first) or first.digest.hex() in repr(first):
        pytest.fail("Credential repr exposed protected material")


def test_reserved_service_prefix_cannot_fall_back_to_jwt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unexpected_jwt_verification(*_args: object) -> None:
        pytest.fail("Reserved service credential was routed to the JWT verifier")

    monkeypatch.setenv("KE_DB_PASSWORD", "unit-test-only")
    monkeypatch.setattr(AccessTokenVerifier, "verify", unexpected_jwt_verification)
    auth = AuthSettings(
        issuer="https://identity.example.test",
        audience="ke",
        jwks_url="https://identity.example.test/jwks",
    )
    with TestClient(create_app(auth_settings=auth)) as client:
        for malformed in ("ke_sa_v1_invalid", "ke_sa_v2_invalid", "ke_sa_invalid"):
            response = client.get(
                "/v1/me", headers={"Authorization": f"Bearer {malformed}"}
            )
            assert response.status_code == 401
            assert response.json() == {"detail": "Unauthorized"}
