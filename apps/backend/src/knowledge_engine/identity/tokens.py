import asyncio
import json
import ssl
from pathlib import Path
from time import monotonic

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from jwt import PyJWK
from jwt.exceptions import PyJWTError

from knowledge_engine.identity.principal import VerifiedHuman

_ALGORITHM = "RS256"
_MAX_TOKEN_LENGTH = 16_384
_MAX_JWKS_BYTES = 65_536
_MAX_JWKS_KEYS = 32
_JWKS_TIMEOUT_SECONDS = 3
_JWKS_TTL_SECONDS = 300
_JWKS_REFRESH_INTERVAL_SECONDS = 5


class InvalidAccessToken(Exception):
    """A presented token cannot authenticate a human."""


class KeyServiceUnavailable(Exception):
    """No usable key set could be obtained from the configured issuer."""


class JwksCache:
    def __init__(self, url: str, ca_file: Path | None = None) -> None:
        self._url = url
        self._tls = ssl.create_default_context()
        if ca_file is not None:
            self._tls.load_verify_locations(cafile=ca_file)
        self._lock = asyncio.Lock()
        self._keys: dict[str, PyJWK] = {}
        self._expires_at = 0.0
        self._next_refresh = 0.0
        self._refresh_failed = False

    async def signing_key(self, kid: str) -> PyJWK:
        key = self._fresh_key(kid, monotonic())
        if key is not None:
            return key

        async with self._lock:
            now = monotonic()
            key = self._fresh_key(kid, now)
            if key is not None:
                return key
            if now >= self._next_refresh:
                self._next_refresh = now + _JWKS_REFRESH_INTERVAL_SECONDS
                try:
                    self._keys = await self._fetch_keys()
                except KeyServiceUnavailable:
                    self._refresh_failed = True
                    raise
                self._refresh_failed = False
                self._expires_at = monotonic() + _JWKS_TTL_SECONDS
            if self._refresh_failed or monotonic() >= self._expires_at:
                raise KeyServiceUnavailable
            key = self._keys.get(kid)
            if key is None:
                raise InvalidAccessToken
            return key

    def _fresh_key(self, kid: str, now: float) -> PyJWK | None:
        return self._keys.get(kid) if now < self._expires_at else None

    async def _fetch_keys(self) -> dict[str, PyJWK]:
        try:
            async with asyncio.timeout(_JWKS_TIMEOUT_SECONDS):
                async with (
                    httpx.AsyncClient(
                        verify=self._tls, trust_env=False, follow_redirects=False
                    ) as client,
                    client.stream(
                        "GET", self._url, headers={"Accept-Encoding": "identity"}
                    ) as response,
                ):
                    response.raise_for_status()
                    if (
                        response.headers.get("content-encoding", "identity")
                        != "identity"
                    ):
                        raise KeyServiceUnavailable
                    body = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(body) + len(chunk) > _MAX_JWKS_BYTES:
                            raise KeyServiceUnavailable
                        body.extend(chunk)
            return _parse_jwks(body)
        except (
            httpx.HTTPError,
            httpx.InvalidURL,
            TimeoutError,
            ValueError,
            RecursionError,
        ):
            raise KeyServiceUnavailable from None


def _parse_jwks(body: bytearray) -> dict[str, PyJWK]:
    document = json.loads(body)
    if not isinstance(document, dict):
        raise KeyServiceUnavailable
    entries = document.get("keys")
    if not isinstance(entries, list) or len(entries) > _MAX_JWKS_KEYS:
        raise KeyServiceUnavailable

    keys: dict[str, PyJWK] = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("kty") != "RSA":
            continue
        if (
            entry.get("alg", _ALGORITHM) != _ALGORITHM
            or entry.get("use", "sig") != "sig"
        ):
            continue
        operations = entry.get("key_ops", ["verify"])
        if (
            not isinstance(operations, list)
            or "verify" not in operations
            or "d" in entry
        ):
            continue
        kid = _bounded_text(entry.get("kid"), 128)
        if (
            kid is None
            or _bounded_text(entry.get("n"), 1400) is None
            or _bounded_text(entry.get("e"), 8) is None
        ):
            continue
        try:
            key = PyJWK.from_dict(entry, algorithm=_ALGORITHM)
        except (PyJWTError, ValueError, TypeError, OverflowError):
            continue
        if (
            not isinstance(key.key, RSAPublicKey)
            or not 2048 <= key.key.key_size <= 8192
        ):
            continue
        if kid in keys:
            raise KeyServiceUnavailable
        keys[kid] = key
    if not keys:
        raise KeyServiceUnavailable
    return keys


def _bounded_text(value: object, max_length: int) -> str | None:
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= max_length
        or not value.strip()
    ):
        return None
    if "\0" in value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


class AccessTokenVerifier:
    def __init__(self, issuer: str, audience: str, keys: JwksCache) -> None:
        self._issuer = issuer
        self._audience = audience
        self._keys = keys

    async def verify(self, token: str) -> VerifiedHuman:
        if len(token) > _MAX_TOKEN_LENGTH:
            raise InvalidAccessToken
        try:
            header = jwt.get_unverified_header(token)
            kid = _bounded_text(header.get("kid"), 128)
            if (
                kid is None
                or header.get("alg") != _ALGORITHM
                or header.get("typ") not in ("at+jwt", "application/at+jwt")
                or any(name in header for name in ("crit", "jku", "x5u", "jwk", "x5c"))
            ):
                raise InvalidAccessToken
            key = await self._keys.signing_key(kid)
            claims = jwt.decode(
                token,
                key,
                algorithms=[_ALGORITHM],
                issuer=self._issuer,
                audience=self._audience,
                options={"require": ["iss", "aud", "sub", "exp", "iat"]},
            )
        except (PyJWTError, ValueError, OverflowError, RecursionError):
            raise InvalidAccessToken from None

        subject = _bounded_text(claims.get("sub"), 255)
        expiration, issued_at = claims["exp"], claims["iat"]
        if (
            subject is None
            or claims["aud"] not in (self._audience, [self._audience])
            or claims.get("ke_token_kind") != "human"
            or type(expiration) is not int
            or type(issued_at) is not int
            or expiration <= issued_at
            or ("nbf" in claims and type(claims["nbf"]) is not int)
        ):
            raise InvalidAccessToken
        return VerifiedHuman(
            issuer=self._issuer,
            subject=subject,
            email=(
                _bounded_text(claims.get("email"), 254)
                if claims.get("email_verified") is True
                else None
            ),
            display_name=_bounded_text(claims.get("name"), 200),
        )
