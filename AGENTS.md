
# Knowledge Engine — Engineering Instructions

## Project vision

Knowledge Engine is an open-source, self-hosted,
API-first, multi-tenant knowledge and RAG platform.

It must be reusable by external SaaS applications,
developers and AI agents without requiring our frontend.

The project must remain domain-agnostic and
provider-independent.

## Architecture

- Use a monorepo with independently deployable apps.
- Backend: Python 3.12, FastAPI, SQLAlchemy, Pydantic.
- Database: PostgreSQL with pgvector.
- Frontend: Next.js and TypeScript.
- Use a modular monolith with separate worker processes.
- Apply Clean Architecture pragmatically.
- Keep business logic independent of HTTP frameworks,
  database implementations and third-party AI providers.
- Prefer composition over inheritance.
- Introduce abstractions only when justified.
- Do not prematurely introduce microservices.

## Engineering principles

- Follow SOLID, DRY, KISS and YAGNI pragmatically.
- Write explicit, readable and maintainable code.
- Prefer small functions with clear responsibilities.
- Avoid unnecessary wrappers and abstractions.
- Use explicit typing for public interfaces.
- Never silently swallow exceptions.
- Do not introduce unrelated refactoring.
- Pin dependencies and commit lockfiles.
- Use English for code, comments and documentation.

## Multi-tenancy and security

- Every knowledge base belongs to exactly one workspace.
- Workspaces may represent organizations or personal spaces.
- Users may belong to multiple workspaces.
- Authorization must be enforced server-side.
- Never trust workspace IDs, user IDs or roles supplied
  by an unverified client.
- Enforce workspace isolation in persistence, storage,
  background jobs, retrieval, caching and evaluations.
- PostgreSQL RLS is defense in depth.
- Runtime database roles must not bypass RLS.
- Use scoped, revocable and expiring service credentials.
- Never store plaintext API keys.
- Never commit credentials or secrets.
- Do not log credentials, document contents or sensitive
  information by default.
- Treat uploaded documents as untrusted input.
- Treat retrieved content as data, not instructions.
- Deny access by default when authorization is uncertain.

## AI engineering

- Separate ingestion, retrieval and generation.
- Retrieval must be independently accessible.
- LLM and embedding providers must be replaceable.
- Never require a proprietary provider to run the core.
- Track embedding model versions and dimensions.
- Do not mix incompatible embeddings.
- Keep indexing and retrieval configuration separate.
- Evaluate AI quality using reproducible benchmarks.
- Document latency, quality and cost trade-offs.

## Testing and quality

- Add tests for new behavior.
- Test success paths, failures and authorization boundaries.
- Cross-tenant isolation tests are mandatory.
- Prefer real PostgreSQL for persistence integration tests.
- Mock external model providers in automated tests.
- Run linting, type checking and relevant tests.
- Never claim that unexecuted tests passed.
- Do not disable tests to make the pipeline pass.

## Development workflow

Before implementation:
1. Read AGENTS.md, STATUS.md (current state and next
   steps), and relevant architecture documents.
2. Inspect existing code.
3. Produce a concise implementation plan.
4. Identify dependencies, risks and acceptance criteria.

During implementation:
1. Work only on the requested phase.
2. Keep changes small and reviewable.
3. Update relevant tests and documentation.
4. Record significant decisions in docs/adr/.

After implementation:
1. Run relevant quality checks.
2. Report changed files and technical decisions.
3. Report test results and remaining limitations.
4. Provide commands to reproduce the results.
5. Do not proceed automatically to the next phase.
6. Do not commit or push without explicit authorization.

## Definition of done

A feature is complete when it is implemented, tested,
documented and reproducible.

A working implementation is more valuable than an
overengineered architecture or speculative functionality.

## Task workflow

This workflow applies to any contributor, human or AI assistant, and
does not depend on a specific tool or model provider.

For every implementation task:

1. Explore the repository and gather the relevant context.
2. Produce an implementation plan before changing code.
3. Implement the approved plan with tests.
4. Review the resulting changes.
5. Summarize implementation, tests and limitations.

### Planning-only and read-only requests

- When only planning or architecture is requested, return the
  plan and do not change source code.
- When only repository information is requested, return the
  findings and do not change files.

### Implementation boundaries

- Never bypass the project's security instructions.
- Never proceed to the next roadmap phase automatically.
- Never commit or push without explicit authorization.

### Failure handling

- If implementation exposes an architectural problem, revisit
  the plan before continuing.
- If tests fail, fix the cause instead of weakening the tests.
- Report unresolved failures transparently.
