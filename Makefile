.PHONY: sync check openapi web-check web-e2e production-smoke integration integration-identity integration-workspaces integration-service-accounts integration-provisioning integration-isolation integration-knowledge-bases integration-ingestion integration-retrieval integration-hnsw integration-operations integration-evaluation-runs integration-evaluation benchmark-retrieval

sync:
	cd apps/backend && uv sync --locked
	cd clients/python && uv sync --locked

check: sync
	cd apps/backend && uv run --locked ruff check .
	cd apps/backend && uv run --locked ruff format --check .
	cd apps/backend && uv run --locked mypy src migrations tests
	cd apps/backend && uv run --locked pytest -m 'not integration'
	cd clients/python && uv run --locked ruff check .
	cd clients/python && uv run --locked ruff format --check .
	cd clients/python && uv run --locked mypy src tests
	cd clients/python && uv run --locked pytest

web-check:
	cd apps/web && npm ci && npm run check && npm run build

web-e2e: sync
	bash infra/web/e2e.sh

production-smoke: sync
	bash infra/production/smoke.sh

openapi: sync
	cd apps/backend && uv run --locked --no-env-file python -m knowledge_engine.core.openapi ../../docs/api/openapi.json

integration: sync
	cd apps/backend && uv --quiet run --locked $(if $(wildcard .env),--env-file ../../.env) pytest -m 'integration and not identity_integration and not workspace_integration and not service_integration and not provisioning_integration and not isolation_integration and not knowledge_base_integration and not ingestion_integration and not retrieval_integration and not hnsw_integration and not operations_integration and not evaluation_runs_integration and not retrieval_benchmark and not evaluation_integration'

integration-identity: sync
	bash infra/postgres/test-identity.sh

integration-workspaces: sync
	bash infra/postgres/test-identity.sh workspace_integration

integration-service-accounts: sync
	bash infra/postgres/test-identity.sh service_integration

integration-provisioning: sync
	bash infra/postgres/test-identity.sh provisioning_integration

integration-isolation: sync
	bash infra/postgres/test-identity.sh isolation_integration

integration-knowledge-bases: sync
	bash infra/postgres/test-identity.sh knowledge_base_integration

integration-ingestion: sync
	bash infra/postgres/test-identity.sh ingestion_integration

integration-retrieval: sync
	bash infra/postgres/test-identity.sh retrieval_integration

integration-hnsw: sync
	bash infra/postgres/test-identity.sh hnsw_integration

integration-operations: sync
	bash infra/postgres/test-identity.sh operations_integration

integration-evaluation-runs: sync
	bash infra/postgres/test-identity.sh evaluation_runs_integration

benchmark-retrieval:
	bash infra/postgres/test-identity.sh retrieval_benchmark

integration-evaluation: sync
	bash infra/postgres/test-identity.sh evaluation_integration
