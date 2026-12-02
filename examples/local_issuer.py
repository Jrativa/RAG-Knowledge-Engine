"""Loopback-only HTTPS issuer fixture for manual development checks."""

import argparse
import json
import os
import ssl
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path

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


def initialize(directory: Path) -> None:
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
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    server = (
        certificate(server_name, ca_name, server_key.public_key())
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(IPv4Address(HOST))]),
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


def serve(directory: Path, port: int) -> None:
    body = (directory / "jwks.json").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != JWKS_PATH:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory / "tls.pem", directory / "tls-key.pem")
    with ThreadingHTTPServer((HOST, port), Handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.serve_forever()


def mint(directory: Path, port: int, subject: str) -> str:
    key = serialization.load_pem_private_key(
        (directory / "signing-key.pem").read_bytes(), password=None
    )
    if not isinstance(key, RSAPrivateKey):
        raise TypeError("Expected a local RSA signing key")
    now = int(datetime.now(UTC).timestamp())
    return jwt.encode(
        {
            "iss": f"https://{HOST}:{port}",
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
    args = parser.parse_args()
    if args.action == "init":
        initialize(args.directory)
    elif args.action == "serve":
        serve(args.directory, args.port)
    else:
        print(mint(args.directory, args.port, args.subject))


if __name__ == "__main__":
    main()
