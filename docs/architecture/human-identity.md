# Human identity

Phase 1.1 authenticates humans on `GET /v1/me`. It returns the caller's local
UUID, email, and display name. Both profile fields are nullable. The endpoint
uses the same profile for an existing user even if later tokens carry
different profile claims. It sends `Cache-Control: no-store`.

## Configure a trusted issuer

Configure the following in the API process or in Compose's environment file.

| Setting | Purpose |
| --- | --- |
| `KE_AUTH_ISSUER` | Exact HTTPS issuer identifier as it appears in the signed token |
| `KE_AUTH_AUDIENCE` | Audience dedicated to Knowledge Engine |
| `KE_AUTH_JWKS_URL` | Static HTTPS endpoint for the issuer's public signing keys |
| `KE_AUTH_JWKS_CA_FILE` | Optional path, visible to the API process, to a trusted CA certificate in PEM format |
| `KE_AUTH_ALLOW_JIT` | Provision a new local user on first verified human access when explicitly enabled. Defaults to `false` |

Leave the three issuer settings empty to keep human authentication closed.
Liveness and readiness work with this configuration. Supply all three
together to enable authentication.

The issuer must sign OAuth access tokens with `RS256`. It must reserve the
signed `ke_token_kind` claim with value `human` for access tokens issued
through a verified end-user flow. Apply that rule at the issuer and ensure
client credentials, service accounts, and client-provided claims cannot
produce this marker. An issuer without that guarantee cannot be used for
human authentication.

Tokens must carry `typ` of `at+jwt` or `application/at+jwt`, an RSA key ID
in `kid`, and signed `iss`, `aud`, `sub`, `iat`, and `exp` claims. The
audience can be a string or a one-item array with the configured value.
Timestamps are integer seconds since the Unix epoch. If present, `nbf` must
also be valid. An active user is keyed by the exact `(iss, sub)` pair. Email
is saved on JIT enrollment only if the issuer also sets the boolean
`email_verified` to `true`. Email and display name never establish identity.

Publish a distinct `kid` for every signing key. Each API process caches
validated keys for up to five minutes. A request for an unknown `kid` can
refresh the set, with at most one refresh attempt per five seconds per
process. Publish new keys before use and maintain overlapping keys through
the planned token lifetime during routine rotation.

## Response contract

| Status | Meaning |
| --- | --- |
| `200` | Verified, active local user |
| `401` | Missing or invalid token, or human access is closed for this request |
| `503` | The API could not obtain usable signing keys or could not resolve identity in PostgreSQL |

All `401` responses carry a `WWW-Authenticate: Bearer` challenge. The response
and logs omit token claims, database credentials, and key retrieval details.
Keep the runtime database credential private to the API. A direct database
caller holding it can invoke the exact resolver without token verification.
The [local issuer walkthrough](../security/local-human-identity.md) shows how
to enroll and suspend a user with the migration role.
