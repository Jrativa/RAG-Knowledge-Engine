"""Loopback HTTPS issuer and OIDC provider for local development.

By default it listens on 127.0.0.1 only. --hostname serves it under a
container name, such as "issuer" on a private Compose network, for smoke
tests of the production images. It signs in anyone who can reach it, so
never publish its port.
"""

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.rsa import (
    RSAPrivateKey,
    RSAPublicKey,
    generate_private_key,
)
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from jwt.algorithms import RSAAlgorithm

HOST = "127.0.0.1"
JWKS_PATH = "/.well-known/jwks.json"
DISCOVERY_PATH = "/.well-known/openid-configuration"
AUTHORIZE_PATH = "/authorize"
TOKEN_PATH = "/token"
CLIENT_ID = "knowledge-engine-web"
REDIRECT_URI = "http://127.0.0.1:3000/auth/callback"
TOKEN_LIFETIME = 900
CODE_LIFETIME = 60
MAX_FORM_BYTES = 16_384
_PKCE = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_FORWARDED = {
    "client_id",
    "redirect_uri",
    "response_type",
    "scope",
    "state",
    "nonce",
    "code_challenge",
    "code_challenge_method",
}
KID = "local-dev-signing-key"
AUDIENCE = "knowledge-engine-local-api"


def certificate(
    name: x509.Name,
    issuer: x509.Name,
    public_key: RSAPublicKey,
) -> x509.CertificateBuilder:
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(issuer)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=7))
    )


def write_key(path: Path, key: RSAPrivateKey) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )


def initialize(directory: Path, hostname: str = HOST) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    ca_key = generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "Knowledge Engine local CA")]
    )
    ca = (
        certificate(ca_name, ca_name, ca_key.public_key())
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, None, None),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    server_key = generate_private_key(public_exponent=65537, key_size=2048)
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    names: list[x509.GeneralName] = [x509.IPAddress(IPv4Address(HOST))]
    if hostname != HOST:
        names.append(x509.DNSName(hostname))
    server = (
        certificate(server_name, ca_name, server_key.public_key())
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName(names),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    signing_key = generate_private_key(public_exponent=65537, key_size=2048)
    write_key(directory / "tls-key.pem", server_key)
    write_key(directory / "signing-key.pem", signing_key)
    (directory / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (directory / "tls.pem").write_bytes(server.public_bytes(serialization.Encoding.PEM))
    public = RSAAlgorithm.to_jwk(signing_key.public_key(), as_dict=True)
    public.update({"kid": KID, "alg": "RS256", "use": "sig"})
    (directory / "jwks.json").write_text(
        json.dumps({"keys": [public]}), encoding="utf-8"
    )


@dataclass(frozen=True)
class _Grant:
    subject: str
    email: str | None
    name: str | None
    redirect_uri: str
    challenge: str
    nonce: str | None
    scope: str
    expires_at: float


class LocalOIDC:
    """A single-client OIDC provider with a sign-in form instead of passwords.

    Anyone who can reach the loopback port can sign in as any subject, so this
    is only a development fixture. It implements the authorization code flow
    with mandatory S256 PKCE and issues access tokens in the shape the API
    requires.
    """

    def __init__(
        self,
        directory: Path,
        port: int,
        client_id: str,
        redirect_uri: str,
        token_lifetime: int = TOKEN_LIFETIME,
        hostname: str = HOST,
    ) -> None:
        self.key = _signing_key(directory)
        self.jwks = (directory / "jwks.json").read_bytes()
        self.issuer = f"https://{hostname}:{port}"
        self.client_id = client_id
        self.redirect_uri = redirect_uri
        self.token_lifetime = token_lifetime
        self._codes: dict[str, _Grant] = {}
        self._lock = threading.Lock()

    def metadata(self) -> dict[str, object]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}{AUTHORIZE_PATH}",
            "token_endpoint": f"{self.issuer}{TOKEN_PATH}",
            "jwks_uri": f"{self.issuer}{JWKS_PATH}",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": ["openid", "profile", "email"],
            "authorization_response_iss_parameter_supported": True,
        }

    def check_authorization(self, params: dict[str, str]) -> str | None:
        """Return an error, or None if the request may show the sign-in form."""
        if params.get("client_id") != self.client_id:
            return "Unknown client_id"
        if params.get("redirect_uri") != self.redirect_uri:
            return "Unregistered redirect_uri"
        if params.get("response_type") != "code":
            return "Only response_type=code is supported"
        if params.get("code_challenge_method") != "S256" or not _PKCE.fullmatch(
            params.get("code_challenge", "")
        ):
            return "An S256 code_challenge is required"
        if "openid" not in params.get("scope", "").split():
            return "The openid scope is required"
        return None

    def approve(self, params: dict[str, str]) -> str:
        """Record a grant for the submitted subject and return the redirect URL."""
        subject = params.get("subject", "").strip()
        if not subject or len(subject) > 255:
            raise ValueError("Enter a subject of 1 to 255 characters")
        code = secrets.token_urlsafe(32)
        grant = _Grant(
            subject=subject,
            email=params.get("email", "").strip() or None,
            name=params.get("name", "").strip() or None,
            redirect_uri=params["redirect_uri"],
            challenge=params["code_challenge"],
            nonce=params.get("nonce") or None,
            scope=params["scope"],
            expires_at=time.monotonic() + CODE_LIFETIME,
        )
        with self._lock:
            self._codes[code] = grant
        query = {"code": code, "iss": self.issuer}
        if params.get("state"):
            query["state"] = params["state"]
        return f"{grant.redirect_uri}?{urlencode(query)}"

    def exchange(self, form: dict[str, str]) -> dict[str, object]:
        """Redeem a code once. Raise ValueError with an OAuth error code."""
        if form.get("grant_type") != "authorization_code":
            raise ValueError("unsupported_grant_type")
        if form.get("client_id") != self.client_id:
            raise ValueError("invalid_client")
        with self._lock:
            grant = self._codes.pop(form.get("code", ""), None)
        verifier = form.get("code_verifier", "")
        if (
            grant is None
            or grant.expires_at < time.monotonic()
            or form.get("redirect_uri") != grant.redirect_uri
            or not _PKCE.fullmatch(verifier)
            or not hmac.compare_digest(_challenge(verifier), grant.challenge)
        ):
            raise ValueError("invalid_grant")
        now = int(datetime.now(UTC).timestamp())
        identity: dict[str, object] = {"sub": grant.subject}
        if grant.email:
            identity.update(email=grant.email, email_verified=True)
        if grant.name:
            identity["name"] = grant.name
        access = {
            **identity,
            "iss": self.issuer,
            "aud": AUDIENCE,
            "client_id": self.client_id,
            "scope": grant.scope,
            "iat": now,
            "exp": now + self.token_lifetime,
            "jti": secrets.token_urlsafe(16),
            "ke_token_kind": "human",
        }
        id_token = {
            **identity,
            "iss": self.issuer,
            "aud": self.client_id,
            "iat": now,
            "exp": now + self.token_lifetime,
        }
        if grant.nonce:
            id_token["nonce"] = grant.nonce
        return {
            "access_token": self._sign(access, "at+jwt"),
            "id_token": self._sign(id_token, "JWT"),
            "token_type": "Bearer",
            "expires_in": self.token_lifetime,
            "scope": grant.scope,
        }

    def _sign(self, claims: dict[str, object], kind: str) -> str:
        return jwt.encode(
            claims, self.key, algorithm="RS256", headers={"typ": kind, "kid": KID}
        )


def _signing_key(directory: Path) -> RSAPrivateKey:
    key = serialization.load_pem_private_key(
        (directory / "signing-key.pem").read_bytes(), password=None
    )
    if not isinstance(key, RSAPrivateKey):
        raise TypeError("Expected a local RSA signing key")
    return key


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _sign_in_page(params: dict[str, str], error: str | None = None) -> bytes:
    hidden = "".join(
        f'<input type="hidden" name="{escape(key)}" value="{escape(value)}">'
        for key, value in params.items()
        if key in _FORWARDED
    )
    notice = f'<p role="alert">{escape(error)}</p>' if error else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Local development sign-in</title></head>
<body style="font-family: system-ui; max-width: 28rem; margin: 4rem auto">
<h1>Local development sign-in</h1>
<p>This loopback issuer signs in any subject. Never expose it.</p>{notice}
<form method="post" action="{AUTHORIZE_PATH}">{hidden}
<p><label>Subject <input name="subject" value="local-dev-user" required></label></p>
<p><label>Email <input name="email" type="email"></label></p>
<p><label>Display name <input name="name"></label></p>
<p><button type="submit">Sign in</button></p>
</form></body></html>""".encode()


def create_server(
    provider: LocalOIDC, port: int, tls: ssl.SSLContext, bind: str = HOST
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if url.path == JWKS_PATH:
                self._send(200, provider.jwks, "application/json")
            elif url.path == DISCOVERY_PATH:
                self._json(200, provider.metadata())
            elif url.path == AUTHORIZE_PATH:
                params = dict(parse_qsl(url.query))
                error = provider.check_authorization(params)
                if error:
                    self._send(400, error.encode(), "text/plain; charset=utf-8")
                else:
                    self._send(200, _sign_in_page(params), "text/html; charset=utf-8")
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            url = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_FORM_BYTES:
                self.send_error(413)
                return
            form = dict(parse_qsl(self.rfile.read(length).decode("utf-8")))
            if url.path == AUTHORIZE_PATH:
                error = provider.check_authorization(form)
                if error:
                    self._send(400, error.encode(), "text/plain; charset=utf-8")
                    return
                try:
                    location = provider.approve(form)
                except ValueError as invalid:
                    page = _sign_in_page(form, str(invalid))
                    self._send(400, page, "text/html; charset=utf-8")
                    return
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif url.path == TOKEN_PATH:
                try:
                    self._json(200, provider.exchange(form))
                except ValueError as error:
                    self._json(400, {"error": str(error)})
            else:
                self.send_error(404)

        def _json(self, status: int, body: dict[str, object]) -> None:
            self._send(status, json.dumps(body).encode(), "application/json")

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer((bind, port), Handler)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    return server


def serve(
    directory: Path,
    port: int,
    client_id: str,
    redirect_uri: str,
    hostname: str = HOST,
) -> None:
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(directory / "tls.pem", directory / "tls-key.pem")
    provider = LocalOIDC(directory, port, client_id, redirect_uri, hostname=hostname)
    # A container name must accept connections from its network.
    bind = HOST if hostname == HOST else "0.0.0.0"  # noqa: S104
    with create_server(provider, port, tls, bind) as server:
        server.serve_forever()


def mint(directory: Path, port: int, subject: str, hostname: str = HOST) -> str:
    key = _signing_key(directory)
    now = int(datetime.now(UTC).timestamp())
    return jwt.encode(
        {
            "iss": f"https://{hostname}:{port}",
            "aud": AUDIENCE,
            "sub": subject,
            "iat": now,
            "exp": now + 300,
            "ke_token_kind": "human",
        },
        key,
        algorithm="RS256",
        headers={"typ": "at+jwt", "kid": KID},
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "serve", "mint"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--port", type=int, default=9443)
    parser.add_argument("--subject", default="local-dev-user")
    parser.add_argument("--client-id", default=CLIENT_ID)
    parser.add_argument("--redirect-uri", default=REDIRECT_URI)
    parser.add_argument("--hostname", default=HOST)
    args = parser.parse_args()
    if args.action == "init":
        initialize(args.directory, args.hostname)
    elif args.action == "serve":
        serve(
            args.directory, args.port, args.client_id, args.redirect_uri, args.hostname
        )
    else:
        print(mint(args.directory, args.port, args.subject, args.hostname))


if __name__ == "__main__":
    main()
