# Web dashboard

`apps/web` is an optional Next.js administrative dashboard. The API remains
the product: everything the dashboard does goes through the public `/v1`
API with the signed-in human's own access token, so the server-side RBAC and
row-level security apply unchanged. Deployments that only integrate over
the API can leave the dashboard out.

Phase 7 covers sign-in, workspaces, members, knowledge bases, documents,
their indexing and retrieval settings, service accounts with API keys,
retrieval comparisons, and evaluations.

## Pages

| Page | What it does |
| --- | --- |
| Workspaces | List and create workspaces |
| Workspace overview | Details and rename |
| Members | Add, change roles, remove, and transfer ownership |
| Knowledge bases | List and create, with an initial indexing profile and `top_k` |
| Documents | Upload PDF or TXT, watch indexing state, reindex, and delete |
| Ingestion job | Status, attempts, pinned indexing version, and error code |
| Settings | Rename, retrieval defaults, publish an indexing profile, profile history, and delete |
| Service accounts | List and create accounts with a scope ceiling (owners and admins) |
| Service account | Edit, suspend, change the ceiling, issue keys within it, and revoke keys |
| Search | Run one query with one or two retrieval settings side by side, with scores and chunk text |
| Evaluations | Datasets, reports, and dataset creation from ready documents and JSON cases |
| Dataset | Browse versions, run up to four configurations, list reports, and publish a new version |
| Report | Metric means per configuration, per-case scores and errors, and JSON export |

The documents and job pages refresh every few seconds while work is pending
and the tab is visible. Uploads and reindexes send an `Idempotency-Key`
generated with the page, so resubmitting after a network failure does not
queue the work twice. Publishing a profile sends the version the page showed
as `expected_version`, so a concurrent change returns a conflict instead of
being overwritten. New profiles take effect only after documents are
reindexed.

Retrieved chunk text is untrusted document content. The search page renders
it as plain text only, and searches are not stored. Evaluation cases are
edited as JSON, checked by the dashboard and again by the API. Runs are
queued for the evaluation worker. The run page refreshes until the report
is ready and opens it, or explains the failure code. The export
link is a dashboard route that downloads the report with the user's own
access token.

A new API key appears once, in the response to the action that issued it,
with a copy button. The dashboard does not store, log, or render it again,
and reloading the page removes it. Key lists show metadata only. Editors and
viewers see an explanation instead of the account pages, because the API
restricts account management to owners and admins.

## Architecture

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as Dashboard server
    participant I as OIDC issuer
    participant A as Knowledge Engine API
    B->>W: GET /auth/login
    W-->>B: 303 to issuer, sealed login cookie (state, nonce, PKCE verifier)
    B->>I: Sign in
    I-->>B: 302 /auth/callback?code&state&iss
    B->>W: GET /auth/callback
    W->>I: Code + PKCE verifier
    I-->>W: Access token (at+jwt) and ID token
    W-->>B: 303 back, sealed HttpOnly session cookie
    B->>W: Page or Server Action
    W->>A: Bearer access token
    A-->>W: Tenant-scoped JSON
    W-->>B: HTML
```

The dashboard is a backend for frontend (BFF):

- It runs the OIDC authorization code flow with S256 PKCE, state, nonce, and
  issuer checks using `openid-client`. It can be a public client or, with
  `KE_WEB_OIDC_CLIENT_SECRET`, a confidential one.
- The access token lives in an encrypted (`A256GCM`) `HttpOnly`,
  `SameSite=Lax` cookie, named `__Host-ke_session` over HTTPS. Browser
  scripts never see it, and the API needs no CORS.
- The API is called only from the dashboard server, with types generated from
  the committed [OpenAPI contract](../api/openapi.json) by `openapi-typescript`.
  `npm run check:api` fails when they are out of date.
- Mutations are Server Actions. Next.js rejects cross-origin action calls.
  Each action still validates its `FormData` and relies on the API for
  authorization. Sign-out is a same-origin `POST`. Forms keep their input
  when an action fails and work without JavaScript.
- Uploads pass through the dashboard server to the API. Server Action and
  proxy bodies are capped at 11 MB, enough for the API's 10 MiB file limit
  plus multipart overhead. File contents are never logged.
- Every page renders per request with `Cache-Control: private, no-store`.
  Cache Components and shared data caches are off, so tenant data is never
  cached across users.
- A proxy sets a nonce-based Content Security Policy with `strict-dynamic`,
  `frame-ancestors 'none'`, and no `unsafe-inline` scripts.

The session lasts as long as the access token, capped at 12 hours. There is
no refresh token handling yet, so an expired session sends the user through
the issuer again, which is silent while the issuer's own session is active.
A 401 from the API ends the session in the same way.

## Configuration

| Variable | Purpose |
| --- | --- |
| `KE_WEB_API_URL` | API base URL, reached from the dashboard server. HTTPS unless loopback |
| `KE_WEB_API_ALLOW_HTTP` | `true` allows plain HTTP to the API on a private network, such as `http://api:8000` in Compose. Access tokens cross that network |
| `KE_WEB_PUBLIC_URL` | Public origin of the dashboard. The redirect URI is this plus `/auth/callback` |
| `KE_WEB_OIDC_ISSUER` | HTTPS issuer with discovery at `/.well-known/openid-configuration` |
| `KE_WEB_OIDC_CLIENT_ID` | Client registered with the issuer |
| `KE_WEB_OIDC_CLIENT_SECRET` | Optional secret for a confidential client |
| `KE_WEB_OIDC_SCOPE` | Defaults to `openid profile email` |
| `KE_WEB_OIDC_AUDIENCE` | Optional `audience` parameter for issuers that need one to mint API tokens |
| `KE_WEB_SESSION_SECRET` | At least 32 random characters. Rotating it signs everyone out |
| `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` | Set to the same value on every instance when running more than one |

The issuer must issue access tokens the API accepts: RS256, `typ` `at+jwt`,
the API audience, and the `ke_token_kind=human` claim only for end-user
flows. See [human identity](human-identity.md). Behind a reverse proxy, set
`KE_WEB_PUBLIC_URL` to the public origin and forward the `Host` header so
that Server Action origin checks pass.

## Run locally

The [local issuer](../../examples/local_issuer.py) doubles as a development
OIDC provider. Its sign-in form accepts any subject on loopback, so never
expose it.

```bash
issuer_dir="$(mktemp -d)"
uv run --locked --project apps/backend python examples/local_issuer.py init "$issuer_dir"
uv run --locked --project apps/backend python examples/local_issuer.py serve "$issuer_dir" &
```

Start the API on port 8001 as in the
[human identity walkthrough](../security/local-human-identity.md), with
`KE_AUTH_ALLOW_JIT=true` so that a first sign-in creates the user. Then
start the dashboard:

```bash
cd apps/web
cp .env.example .env.local   # then set KE_WEB_SESSION_SECRET
npm ci
NODE_EXTRA_CA_CERTS="$issuer_dir/ca.pem" npm run dev
```

Open `http://127.0.0.1:3000`. To add someone to a workspace, they sign in
once and share the user ID shown in the header.

## Tests

- `npm run check` (or `make web-check`, which also builds) runs the API type
  check, ESLint, TypeScript, and the Vitest unit tests for configuration,
  sealed cookies, redirects, input validation, origin checks, CSP, and API
  error handling.
- `make web-e2e` starts a disposable PostgreSQL, SeaweedFS, and Redis, plus
  the development issuer, a stub OpenAI-compatible embeddings endpoint
  (`infra/web/stub_embeddings.py`), the API, the real ingestion worker and
  scheduler, and the production build of the dashboard. Playwright signs
  people in through the real OIDC flow and checks:
  - workspaces and members: create, rename, add, change roles, remove, viewers
    cannot rename, and non-members get 404;
  - knowledge bases: server-side validation, upload until the worker marks the
    document ready, rejected file types, reindex and its job, retrieval
    settings, publishing a new profile version, viewers cannot upload,
    non-members get 404, and deletion only once documents are cleaned up;
  - service accounts: server-side scope checks, a one-time key that works
    against the API with exactly its scopes and is not shown after reload,
    suspension blocking issuance and pausing the key, immediate revocation,
    and the owner-and-admin restriction;
  - search and evaluations: a side-by-side dense and hybrid comparison, chunk
    text containing markup shown as inert text, case validation, a dense and
    hybrid run with its report and export, a second dataset version, and
    viewers who can read reports and search but cannot run evaluations;
  - sessions: `HttpOnly` cookies, forged cookies ignored, cross-site sign-out
    refused, and a CSP that does not break hydration.

## Limitations

- Members are listed by user ID because the API does not expose other
  members' names or emails.
- The API has no endpoint that lists a document's jobs, so the job page is
  reachable from the upload or reindex confirmation only. A failed
  document's error code is visible there.
- Uploads are buffered by the dashboard server before they reach the API.
- Evaluation reports are untyped in the API contract, so the report page
  reads known fields defensively and skips anything it does not recognize.
- The dataset page finds a dataset by scanning up to 1,000 datasets, because
  the API has no endpoint to read one dataset's metadata.
- The answer generation endpoint has no page yet; evaluations can score
  generation when a generator is configured.
- Session cookies hold the access token and are capped at about 3.8 KB. A
  larger token fails sign-in with a clear error instead of being truncated.
- There is no refresh token support, RP-initiated logout at the issuer, or
  production container image yet. Images arrive with the release phase.
