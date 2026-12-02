.PHONY: sync check integration integration-identity integration-workspaces

sync:
	cd apps/backend && uv sync --locked

check: sync
	cd apps/backend && uv run --locked ruff check .
	cd apps/backend && uv run --locked ruff format --check .
	cd apps/backend && uv run --locked mypy src migrations tests
	cd apps/backend && uv run --locked pytest -m 'not integration'

integration: sync
	cd apps/backend && uv --quiet run --locked $(if $(wildcard .env),--env-file ../../.env) pytest -m 'integration and not identity_integration and not workspace_integration'

integration-identity: sync
	bash infra/postgres/test-identity.sh

integration-workspaces: sync
	bash infra/postgres/test-identity.sh workspace_integration
