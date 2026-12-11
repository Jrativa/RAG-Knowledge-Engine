# Verify Phase 1 tenant isolation

Run the combined PostgreSQL suite from the repository root with Docker
Compose, OpenSSL, uv, and Make.

```sh
make integration-isolation
```

The target starts a disposable PostgreSQL project on a random loopback
port, uses generated credentials, applies migrations through Alembic head,
and removes its database volume. Its explicit temporary environment file
keeps it separate from the development Compose stack. CI runs the same
target alongside the existing Phase 1 suites.

## What the suite verifies

| Boundary | Positive and negative checks |
| --- | --- |
| Human workspaces | A signed human token acts as Admin in one workspace and Viewer in another. Workspace and roster reads follow membership. Denied mutations leave the target unchanged. The same token loses access after membership removal. |
| Service accounts and keys | Service keys can read their bound workspace or roster according to their live scopes. Cross-workspace reads and mismatched nested account or key IDs are denied. Revocation takes effect for the same bearer value. Human administration remains role-scoped. |
| Provisioning | Two integrations can use the same external reference and replay to separate workspace and account IDs. Each sees its own bootstrap keys. Suspension disables the same provisioning credential and leaves service keys subject to their independent lifecycle. |
| PostgreSQL privileges and constraints | The suite inspects effective grants, forced RLS, function ownership, search paths, and execution rights. Global human identities use the resolver boundary. Cross-workspace bindings and invalid creator or Owner attribution fail database integrity checks. |
| Connection reuse | Human, service, and provisioning operations reuse one physical runtime PostgreSQL backend. After commits and rollbacks the next checkout has empty principal settings and sees no tenant rows. |

The application authenticates each caller and sets transaction-local context
for human and service operations. PostgreSQL rechecks the selected
workspace, membership or live key binding, and permitted operations.
Provisioning uses a separately verified credential proof and stable
integration namespace inside PostgreSQL. The runtime database credential
is trusted to invoke these entry points. Keep it private to the API.

Run `make check` for unit tests, lint, and type checks. The targeted
identity, workspace, service-account, and provisioning suites remain
available in [CONTRIBUTING.md](../../CONTRIBUTING.md#backend-checks).

Evaluation databases enforce workspace and knowledge-base scope on datasets,
versions, and reports. The `make integration-evaluation` suite exercises
cross-tenant corpus references, report export authorization and historical
record isolation. A report excludes raw chunks, prompts and provider errors.
