import asyncio
import ssl
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import (
    RSAPrivateKey,
    generate_private_key,
)
from fastapi.testclient import TestClient
from jwt import PyJWK
from jwt.algorithms import RSAAlgorithm
from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from knowledge_engine.identity import routes, tokens
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.principal import HumanPrincipal, VerifiedHuman
from knowledge_engine.identity.tokens import (
    AccessTokenVerifier,
    InvalidAccessToken,
    JwksCache,
    KeyServiceUnavailable,
)
from knowledge_engine.main import create_app

ISSUER = "https://issuer.example.test"
AUDIENCE = "knowledge-engine-api"
JWKS_URL = ISSUER + "/jwks"


@pytest.fixture(scope="module")
def key_pair() -> tuple[RSAPrivateKey, PyJWK]:
    private = generate_private_key(public_exponent=65537, key_size=2048)
    public = RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    key = PyJWK.from_dict(public, algorithm="RS256")
    return private, key


def mint(
    key: RSAPrivateKey,
    *,
    claims: dict[str, object] | None = None,
    headers: dict[str, object] | None = None,
    omit: str | None = None,
) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "opaque-subject",
        "iat": now,
        "exp": now + 300,
        "ke_token_kind": "human",
        "email": "local-user@example.test",
        "email_verified": True,
        "name": "A Person",
        **(claims or {}),
    }
    if omit is not None:
        payload.pop(omit)
    return jwt.encode(
        payload,
        key,
        algorithm="RS256",
        headers={"typ": "at+jwt", "kid": "current", **(headers or {})},
    )


@pytest.fixture
def verifier(
    monkeypatch: pytest.MonkeyPatch, key_pair: tuple[RSAPrivateKey, PyJWK]
) -> AccessTokenVerifier:
    async def keys(_cache: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    monkeypatch.setattr(JwksCache, "_fetch_keys", keys)
    return AccessTokenVerifier(ISSUER, AUDIENCE, JwksCache(JWKS_URL))


def test_token_checks_verified_profile(
    verifier: AccessTokenVerifier, key_pair: tuple[RSAPrivateKey, PyJWK]
) -> None:
    token = mint(key_pair[0], claims={"aud": [AUDIENCE]})
    assert asyncio.run(verifier.verify(token)) == VerifiedHuman(
        ISSUER, "opaque-subject", "local-user@example.test", "A Person"
    )
    redacted = mint(key_pair[0], claims={"email_verified": "true"})
    assert asyncio.run(verifier.verify(redacted)).email is None


@pytest.mark.parametrize(
    "claim,value",
    [
        ("iss", ISSUER + "/"),
        ("aud", "different-client"),
        ("aud", [AUDIENCE, "different-client"]),
        ("sub", ""),
        ("sub", "\x00"),
        ("sub", 123),
        ("exp", 0),
        ("exp", "9999999999"),
        ("iat", 9999999999),
        ("iat", None),
        ("nbf", 9999999999),
        ("ke_token_kind", "service"),
    ],
)
def test_invalid_signed_claims(
    verifier: AccessTokenVerifier,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    claim: str,
    value: object,
) -> None:
    with pytest.raises(InvalidAccessToken):
        asyncio.run(verifier.verify(mint(key_pair[0], claims={claim: value})))


@pytest.mark.parametrize("claim", ["iss", "aud", "sub", "exp", "iat", "ke_token_kind"])
def test_mandatory_claims(
    verifier: AccessTokenVerifier, key_pair: tuple[RSAPrivateKey, PyJWK], claim: str
) -> None:
    with pytest.raises(InvalidAccessToken):
        asyncio.run(verifier.verify(mint(key_pair[0], omit=claim)))


def test_rejects_confused_or_invalid_tokens(
    verifier: AccessTokenVerifier, key_pair: tuple[RSAPrivateKey, PyJWK]
) -> None:
    attacker = generate_private_key(public_exponent=65537, key_size=2048)
    candidates = [
        "malformed",
        "a" * 16_385,
        jwt.encode({}, key="", algorithm="none", headers={"typ": "at+jwt"}),
        jwt.encode({}, "test-only-key-that-is-not-an-rsa-key", algorithm="HS256"),
        mint(attacker),
        mint(key_pair[0], headers={"typ": "JWT"}),
        mint(key_pair[0], headers={"kid": ""}),
        mint(key_pair[0], headers={"kid": "unknown"}),
        mint(key_pair[0], headers={"jku": "https://untrusted.example.test/jwks"}),
    ]
    for token in candidates:
        with pytest.raises(InvalidAccessToken):
            asyncio.run(verifier.verify(token))


def test_cache_rotation_throttling_and_outage(
    monkeypatch: pytest.MonkeyPatch, key_pair: tuple[RSAPrivateKey, PyJWK]
) -> None:
    clock = 100.0
    attempts = 0
    fail = False
    snapshot = {"old": key_pair[1]}
    new_private = generate_private_key(public_exponent=65537, key_size=2048)
    new_public = PyJWK.from_dict(
        RSAAlgorithm.to_jwk(new_private.public_key(), as_dict=True), algorithm="RS256"
    )
    old_token = mint(key_pair[0], headers={"kid": "old"})
    new_token = mint(new_private, headers={"kid": "new"})

    async def keys(_cache: JwksCache) -> dict[str, PyJWK]:
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(0)
        if fail:
            raise KeyServiceUnavailable
        return snapshot

    monkeypatch.setattr(tokens, "monotonic", lambda: clock)
    monkeypatch.setattr(JwksCache, "_fetch_keys", keys)

    async def exercise() -> None:
        nonlocal clock, snapshot, fail
        cache = JwksCache(JWKS_URL)
        verify = AccessTokenVerifier(ISSUER, AUDIENCE, cache).verify
        assert (
            await asyncio.gather(*(cache.signing_key("old") for _ in range(8)))
            == [key_pair[1]] * 8
        )
        assert attempts == 1
        assert (await verify(old_token)).subject == "opaque-subject"
        for kid in ("missing", "another"):
            with pytest.raises(InvalidAccessToken):
                await cache.signing_key(kid)
        assert attempts == 1

        clock += 6
        snapshot = {"new": new_public}
        assert (await verify(new_token)).subject == "opaque-subject"
        assert attempts == 2
        with pytest.raises(InvalidAccessToken):
            await verify(old_token)

        clock += 301
        fail = True
        for _ in range(5):
            with pytest.raises(KeyServiceUnavailable):
                await cache.signing_key("new")
        assert attempts == 3
        clock += 6
        fail = False
        assert await cache.signing_key("new") is new_public
        assert attempts == 4

    asyncio.run(exercise())


class OversizedJwksBody(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"x" * 33_000
        yield b"x" * 33_000


@pytest.mark.parametrize("failure", ["response size", "redirect", "timeout"])
def test_jwks_network_limits(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == JWKS_URL
        if failure == "redirect":
            return httpx.Response(
                302, headers={"Location": "https://redirect.test/jwks"}
            )
        if failure == "timeout":
            await asyncio.sleep(10)
        return httpx.Response(200, stream=OversizedJwksBody())

    real_client = httpx.AsyncClient

    def client(
        *, verify: ssl.SSLContext, trust_env: bool, follow_redirects: bool
    ) -> httpx.AsyncClient:
        assert trust_env is False
        assert follow_redirects is False
        return real_client(
            verify=verify,
            follow_redirects=follow_redirects,
            transport=httpx.MockTransport(handler),
        )

    monkeypatch.setattr(tokens, "_JWKS_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    with pytest.raises(KeyServiceUnavailable):
        asyncio.run(JwksCache(JWKS_URL).signing_key("any"))


def test_configuration_is_closed_unless_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for suffix in ("ISSUER", "AUDIENCE", "JWKS_URL", "JWKS_CA_FILE", "ALLOW_JIT"):
        monkeypatch.delenv(f"KE_AUTH_{suffix}", raising=False)
    assert AuthSettings().issuer is None
    with pytest.raises(ValidationError, match="Configure issuer"):
        AuthSettings(issuer=ISSUER, allow_jit=True)
    with pytest.raises(ValidationError, match="Expected an HTTPS URL"):
        AuthSettings(issuer=ISSUER, audience=AUDIENCE, jwks_url="http://localhost/jwks")


def test_unconfigured_me_does_not_consult_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for suffix in ("ISSUER", "AUDIENCE", "JWKS_URL", "JWKS_CA_FILE", "ALLOW_JIT"):
        monkeypatch.delenv(f"KE_AUTH_{suffix}", raising=False)
    monkeypatch.setenv("KE_DB_PASSWORD", "test-only-password")

    def unexpected_resolution(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Unconfigured identity consulted the database")

    monkeypatch.setattr(routes, "resolve_human", unexpected_resolution)
    with TestClient(create_app()) as client:
        assert client.get("/health/live").status_code == 200
        denied = client.get("/v1/me", headers={"Authorization": "Bearer test-token"})
    assert denied.status_code == 401
    assert denied.headers["WWW-Authenticate"] == "Bearer"


def test_me_contract_with_enabled_identity(
    monkeypatch: pytest.MonkeyPatch,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    capsys: pytest.CaptureFixture[str],
) -> None:
    user_id = UUID("c09d461d-40b8-49af-a4ff-570c495af09a")
    result = "active"

    async def keys(_cache: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    def resolve(
        _engine: Engine, identity: VerifiedHuman, *, allow_jit: bool
    ) -> HumanPrincipal | None:
        assert identity.subject == "opaque-subject"
        assert allow_jit is False
        if result == "outage":
            raise OperationalError(
                None, None, OSError("db-credential-must-stay-private")
            )
        if result == "active":
            return HumanPrincipal(user_id, identity.email, identity.display_name)
        return None

    monkeypatch.setenv("KE_DB_PASSWORD", "db-credential-must-stay-private")
    monkeypatch.setattr(JwksCache, "_fetch_keys", keys)
    monkeypatch.setattr(routes, "resolve_human", resolve)
    config = AuthSettings(issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL)
    with TestClient(create_app(auth_settings=config)) as client:
        denied = client.get("/v1/me")
        assert denied.status_code == 401
        assert denied.headers["WWW-Authenticate"] == "Bearer"
        assert denied.json() == {"detail": "Unauthorized"}
        response = client.get(
            "/v1/me", headers={"Authorization": "Bearer " + mint(key_pair[0])}
        )
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {
            "id": str(user_id),
            "email": "local-user@example.test",
            "display_name": "A Person",
        }
        result = "suspended"
        bearer = {"Authorization": "Bearer " + mint(key_pair[0])}
        assert client.get("/v1/me", headers=bearer).json() == denied.json()
        result = "outage"
        response = client.get("/v1/me", headers=bearer)
        assert response.status_code == 503
        assert response.json() == {"detail": "Authentication unavailable"}
        openapi = client.get("/openapi.json").json()
        assert openapi["paths"]["/v1/me"]["get"]["security"] == [{"HTTPBearer": []}]
    logs = capsys.readouterr().err
    assert "Human authentication backend is unavailable" in logs
    assert "db-credential-must-stay-private" not in logs
    assert "opaque-subject" not in logs
