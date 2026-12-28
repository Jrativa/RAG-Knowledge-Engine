# 0018. Dashboard as a backend for frontend with OIDC sign-in

Status: Accepted

Phase 7 adds an optional Next.js dashboard. The API authenticates humans
only through access tokens from an external OIDC issuer
([ADR 0002](0002-human-identity.md)). The dashboard has to obtain those
tokens without weakening tenant isolation, and it must not be required to
run the platform.

We considered three approaches. A single-page application with PKCE keeps
the token in browser memory, so any XSS can steal it, and the API would
need CORS. Pasting a token works only for development. We chose a backend
for frontend: the Next.js server runs the authorization code flow with S256
PKCE, state, and nonce using `openid-client`, stores the access token in an
encrypted `HttpOnly`, `SameSite=Lax` cookie, and calls the API itself. The
browser never holds a bearer credential, and the API's authorization and
row-level security stay the only enforcement point. The dashboard adds no
privileged credential of its own.

Sessions are stateless sealed cookies (`jose`, `dir` + `A256GCM`, with the
purpose bound in the audience claim), not a server-side store, so the
dashboard scales horizontally with no database. The trade-off is a cookie
size limit and no server-side revocation before token expiry. Sign-out
clears the cookie. The session lifetime equals the access token lifetime,
capped at 12 hours, and refresh tokens are not handled yet.

Mutations use Server Actions, which Next.js protects with origin checks.
Every action validates its input again because actions are reachable
without the UI. Cache Components and shared caches are off, and responses
are `private, no-store`, because tenant data must never be shared across
users through a cache. A proxy issues a per-request nonce CSP, which
requires dynamic rendering anyway.

For local development and CI, `examples/local_issuer.py` gains a minimal
loopback OIDC provider: discovery, an authorization endpoint with a
sign-in form for any subject, and a PKCE-checked, single-use token endpoint.
It issues exactly the access tokens the API requires. It is a fixture, not
a production identity provider.

API types are generated from the committed OpenAPI contract
([ADR 0017](0017-versioned-openapi-and-python-client.md)), so a contract
change that breaks the dashboard fails its type check.

Consequences: operators must register the dashboard's redirect URI with an
issuer that can mint API-compatible tokens. Real issuers often need an
audience parameter and a custom `ke_token_kind` claim. Next.js 16 and
React 19 join the toolchain with a separate npm lockfile and CI job. The
end-to-end suite needs Docker, uv, and Chromium.
