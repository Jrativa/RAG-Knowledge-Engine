# Knowledge Engine dashboard

An optional Next.js administrative dashboard for Knowledge Engine. It signs
humans in through OIDC and manages workspaces through the public `/v1` API.

See the [dashboard architecture](../../docs/architecture/web-dashboard.md)
for configuration, local development, and tests, and
[ADR 0018](../../docs/adr/0018-dashboard-bff-authentication.md) for the
authentication design.

```sh
npm ci
npm run check   # API types, lint, type-check, unit tests
npm run build
```

`AGENTS.md` in this folder is maintained by Next.js for coding assistants.
