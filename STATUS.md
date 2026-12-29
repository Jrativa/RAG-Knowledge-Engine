# Project status

A handoff note for the next working session, human or AI assistant. It says
where the project stands, what is left, and how to resume. Update it at the
end of each session. Last updated: 2026-12-29.

## Where things stand

Phases 0–8 of the [roadmap](ROADMAP.md) are implemented and committed on
`main`. The code is at version **0.1.0**, but **0.1.0 is not released yet**:
no `v0.1.0` tag exists, and nothing is on GHCR or PyPI.

| Phase | State | Main references |
| --- | --- | --- |
| 0 Foundation | Done | [ADR 0001](docs/adr/0001-backend-database-foundation.md) |
| 1 Identity and multi-tenancy | Done | ADRs 0002–0006, [tenant isolation](docs/security/tenant-isolation.md) |
| 2 Knowledge bases | Done | [ADR 0007](docs/adr/0007-knowledge-base-profiles.md) |
| 3 Ingestion | Done | [ADR 0008](docs/adr/0008-document-ingestion.md), [ADR 0016](docs/adr/0016-remote-embeddings-and-character-chunks.md) |
| 4–5 Retrieval and generation | Done | ADRs 0009, 0010, 0015, [ADR 0019](docs/adr/0019-hnsw-dense-search.md) |
| 6 Evaluation | Done | [ADR 0011](docs/adr/0011-versioned-evaluations.md), [ADR 0021](docs/adr/0021-queued-evaluation-runs.md) |
| 7 Dashboard | Done | [ADR 0018](docs/adr/0018-dashboard-bff-authentication.md), [web dashboard](docs/architecture/web-dashboard.md) |
| 8 Open-source release | Done in code, release pending | ADRs 0017, 0020, 0022–0024, [releasing](docs/releasing.md) |
| 9 Advanced extensions | Not started | [ROADMAP.md](ROADMAP.md) |

### Work done in the latest sessions

An audit of the Codex-built repository led to a plan, executed step by step:

- Service key scopes for retrieval, documents, evaluations, and
  `knowledge_bases:write`, so integrations need no human token.
- OpenAI-compatible generation and remote embeddings with character chunks.
- Versioned OpenAPI contract (`docs/api/openapi.json`) and the typed Python
  client (`clients/python`).
- The Next.js dashboard (BFF with OIDC): workspaces, members, knowledge
  bases, documents, settings, service accounts, retrieval comparison, and
  evaluations.
- HNSW indexes, per-credential rate limits, Prometheus metrics, and queued
  evaluation runs with a dedicated worker.
- Production images (backend, backend `-models`, web), the hardened
  `compose.production.yaml`, `make production-smoke`, the
  [quickstart](docs/quickstart.md), the [deployment guide](docs/deployment.md),
  and [`examples/saas_onboarding.py`](examples/saas_onboarding.py).
- Version 0.1.0, [CHANGELOG.md](CHANGELOG.md), and the release workflow
  (`.github/workflows/release.yml`).
- The `.codex` folder was removed.

### Last verified results (2026-12-29, before the 0.1.0 commit)

- `make check`: backend 160 passed (ruff, mypy strict), client 89 passed.
- Client tests on Python 3.11, 3.12, and 3.13: 89 passed each.
- All 12 PostgreSQL integration suites passed (`make integration-*`).
- `make web-check`: 78 passed, build passed. `make web-e2e`: 5 passed.
- `make production-smoke`: passed with the plain and `-models` backends.
- The `-models` image built and ran on linux/amd64 (emulated) and arm64.
- actionlint and shellcheck: no findings.
- The release workflow itself has **never run** on GitHub.

## Next: publish 0.1.0

These steps need the maintainer's accounts. See [docs/releasing.md](docs/releasing.md).

1. On PyPI, add a pending trusted publisher for `knowledge-engine-client`:
   owner `Jrativa`, repository `RAG-Knowledge-Engine`, workflow
   `release.yml`, environment `pypi`. The name was free on 2026-12-29.
2. On GitHub, create the `pypi` environment (optionally with a required
   reviewer) and a ruleset that protects `v*` tags.
3. If the release happens on another day, change the date of
   `## [0.1.0]` in `CHANGELOG.md` and run
   `bash infra/release/check-version.sh 0.1.0`.
4. Tag and push:
   `git tag --annotate v0.1.0 --message "Knowledge Engine 0.1.0" && git push origin v0.1.0`
5. Follow the **Release** workflow. Expect the arm64 `-models` build to be
   slow (QEMU, up to two hours). If it fails, see "When a release fails" in
   [docs/releasing.md](docs/releasing.md).
6. Make the three GHCR packages public and link them to the repository.
7. Verify: `gh attestation verify oci://ghcr.io/jrativa/knowledge-engine-backend:0.1.0 --owner jrativa`
   and `pip install knowledge-engine-client==0.1.0`.

## Remaining work

### Small debt found along the way

Each item is independent and small. None is required for 0.1.0.

- Evaluation runs: cancellation, and an `Idempotency-Key` on
  `POST /evaluation-runs`.
- Metrics for the ingestion and evaluation workers (only the API exports
  them today).
- Rename the `query_rewrite` value `ollama`, which also covers
  OpenAI-compatible servers. This needs an additive API change and a
  deprecation, per [docs/api/versioning.md](docs/api/versioning.md).
- Dashboard: refresh tokens, so sessions survive access token expiry.
- API: list the jobs of a document; read dataset metadata without a
  version.
- OpenAPI: a typed schema for evaluation reports (today a free-form object).
- Dashboard: a `/generate` page for grounded answers.
- Per-workspace rate limits and quotas (today only per credential).
- Memory limits in `compose.production.yaml`.
- Native arm64 runners instead of QEMU in the release workflow.
- `examples/local_issuer.py` has two mypy errors (`KeyUsage` arguments).
  `examples/` is not part of `make check`.
- `ROADMAP.md` has no summary paragraphs for phases 7 and 8.

### Phase 9: advanced extensions

Not planned in detail yet. The roadmap lists multimodal retrieval, document
vision, connectors, MCP, knowledge-base permissions, agentic RAG, GraphRAG,
cloud examples, Terraform, and scaling. Start with a plan and the choice of
the first extension; do not begin implementation without approval.

## How to resume

1. Read [AGENTS.md](AGENTS.md) (rules), this file, and the ADRs for the area.
2. Check the state: `git log --oneline -5`, `git status`, `git tag`.
3. Run the quick checks: `make check` and `make web-check`. Integration
   suites start disposable PostgreSQL containers: `make integration-<suite>`.
4. Before a change that reaches the API, regenerate and review the contract
   with `make openapi`, then `npm run generate:api` in `apps/web`.
5. Before anything that touches deployment or images, run
   `make production-smoke`.

### Working agreement with the maintainer

- Plan first, then implement one step at a time; never start the next step
  or phase without being asked.
- Never commit or push. At the end of each step, report the changes,
  decisions, test results, and limitations, the lists of what is done and
  what is left, and suggest a short English commit message.
- Conversation is in Spanish; code, comments, and documentation in English.
- Use `uv` for Python environments (`uvx uv@0.11.16 lock` for lockfiles).
