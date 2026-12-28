"""The development OIDC issuer issues tokens the API accepts."""

import asyncio
import base64
import hashlib
import importlib.util
import secrets
import socket
import ssl
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from knowledge_engine.identity.tokens import AccessTokenVerifier, JwksCache

_SOURCE = Path(__file__).parents[3] / "examples" / "local_issuer.py"
REDIRECT = "http://127.0.0.1:3000/auth/callback"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("local_issuer", _SOURCE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


issuer_module = _load()


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture(scope="module")
def issuer(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    directory = tmp_path_factory.mktemp("issuer")
    issuer_module.initialize(directory)
    port = _free_port()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(directory / "tls.pem", directory / "tls-key.pem")
    provider = issuer_module.LocalOIDC(
        directory, port, issuer_module.CLIENT_ID, REDIRECT
    )
    server = issuer_module.create_server(provider, port, tls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(
            base_url=provider.issuer,
            verify=ssl.create_default_context(cafile=directory / "ca.pem"),
        ) as client:
            yield {"client": client, "provider": provider, "directory": directory}
    finally:
        server.shutdown()
        server.server_close()


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _authorize(challenge: str, **overrides: str) -> dict[str, str]:
    return {
        "client_id": issuer_module.CLIENT_ID,
        "redirect_uri": REDIRECT,
        "response_type": "code",
        "scope": "openid profile email",
        "state": "opaque-state",
        "nonce": "opaque-nonce",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **overrides,
    }


def _sign_in(client: httpx.Client, challenge: str, **fields: str) -> str:
    response = client.post(
        "/authorize",
        data={**_authorize(challenge), "subject": "dev-user", **fields},
    )
    assert response.status_code == 302
    location = urlsplit(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == REDIRECT
    query = parse_qs(location.query)
    assert query["state"] == ["opaque-state"]
    assert query["iss"] == [str(client.base_url).rstrip("/")]
    return query["code"][0]


def test_discovery_advertises_code_flow_with_pkce(issuer: dict[str, Any]) -> None:
    metadata = issuer["client"].get("/.well-known/openid-configuration").json()
    assert metadata["issuer"] == issuer["provider"].issuer
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert metadata["token_endpoint_auth_methods_supported"] == ["none"]


@pytest.mark.parametrize(
    "override",
    [
        {"client_id": "other"},
        {"redirect_uri": "https://attacker.test/callback"},
        {"code_challenge_method": "plain"},
        {"code_challenge": "short"},
        {"scope": "profile"},
        {"response_type": "token"},
    ],
)
def test_authorize_rejects_unsafe_requests_without_redirecting(
    issuer: dict[str, Any], override: dict[str, str]
) -> None:
    _, challenge = _pkce()
    response = issuer["client"].get(
        "/authorize", params=_authorize(challenge, **override)
    )
    assert response.status_code == 400
    assert "location" not in response.headers


def test_sign_in_form_escapes_forwarded_parameters(issuer: dict[str, Any]) -> None:
    _, challenge = _pkce()
    page = issuer["client"].get(
        "/authorize", params=_authorize(challenge, state='"><script>x</script>')
    )
    assert page.status_code == 200
    assert "<script>x" not in page.text and "&lt;script&gt;" in page.text


def test_code_exchange_issues_tokens_the_api_accepts(issuer: dict[str, Any]) -> None:
    client: httpx.Client = issuer["client"]
    verifier, challenge = _pkce()
    code = _sign_in(client, challenge, email="dev@example.test", name="Dev User")
    form = {
        "grant_type": "authorization_code",
        "client_id": issuer_module.CLIENT_ID,
        "redirect_uri": REDIRECT,
        "code": code,
        "code_verifier": verifier,
    }
    tokens = client.post("/token", data=form)
    assert tokens.status_code == 200, tokens.text
    body = tokens.json()
    assert body["token_type"] == "Bearer" and body["expires_in"] > 0

    keys = JwksCache(
        f"{issuer['provider'].issuer}/.well-known/jwks.json",
        issuer["directory"] / "ca.pem",
    )
    verifier_api = AccessTokenVerifier(
        issuer["provider"].issuer, issuer_module.AUDIENCE, keys
    )
    human = asyncio.run(verifier_api.verify(body["access_token"]))
    assert human.subject == "dev-user"
    assert human.email == "dev@example.test" and human.display_name == "Dev User"

    replay = client.post("/token", data=form)
    assert replay.status_code == 400 and replay.json() == {"error": "invalid_grant"}


@pytest.mark.parametrize(
    "change",
    [
        {"code_verifier": secrets.token_urlsafe(48)},
        {"redirect_uri": "http://127.0.0.1:3000/other"},
        {"client_id": "other"},
        {"grant_type": "refresh_token"},
    ],
)
def test_code_exchange_rejects_mismatches(
    issuer: dict[str, Any], change: dict[str, str]
) -> None:
    client: httpx.Client = issuer["client"]
    verifier, challenge = _pkce()
    code = _sign_in(client, challenge)
    form = {
        "grant_type": "authorization_code",
        "client_id": issuer_module.CLIENT_ID,
        "redirect_uri": REDIRECT,
        "code": code,
        "code_verifier": verifier,
        **change,
    }
    response = client.post("/token", data=form)
    assert response.status_code == 400
    assert "access_token" not in response.json()


def test_blank_subject_is_refused(issuer: dict[str, Any]) -> None:
    _, challenge = _pkce()
    response = issuer["client"].post(
        "/authorize", data={**_authorize(challenge), "subject": "  "}
    )
    assert response.status_code == 400 and "location" not in response.headers
