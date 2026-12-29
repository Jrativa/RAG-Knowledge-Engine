"""The versioned OpenAPI contract: stable operation IDs and its export."""

import argparse
import json
import sys
from importlib.metadata import version
from pathlib import Path

from fastapi import FastAPI
from fastapi.routing import APIRoute

API_VERSION = version("knowledge-engine")

# Clients and generated SDKs name methods after these IDs, so they are part of
# the contract. Each route must be listed: an unlisted one fails app creation.
_OPERATION_IDS: dict[tuple[str, str], str] = {
    ("identity", "me"): "get_current_principal",
    ("workspaces", "create_workspace"): "create_workspace",
    ("workspaces", "list_workspaces"): "list_workspaces",
    ("workspaces", "get_workspace"): "get_workspace",
    ("workspaces", "rename_workspace"): "rename_workspace",
    ("workspaces", "list_members"): "list_members",
    ("workspaces", "add_member"): "add_member",
    ("workspaces", "change_member_role"): "change_member_role",
    ("workspaces", "remove_member"): "remove_member",
    ("workspaces", "transfer_ownership"): "transfer_ownership",
    ("service accounts", "create_account"): "create_service_account",
    ("service accounts", "list_accounts"): "list_service_accounts",
    ("service accounts", "get_account"): "get_service_account",
    ("service accounts", "update_account"): "update_service_account",
    ("service accounts", "issue_key"): "issue_service_key",
    ("service accounts", "list_keys"): "list_service_keys",
    ("service accounts", "revoke_key"): "revoke_service_key",
    ("workspace provisioning", "put"): "put_provisioned_workspace",
    ("workspace provisioning", "issue"): "issue_bootstrap_key",
    ("workspace provisioning", "list_keys"): "list_bootstrap_keys",
    ("workspace provisioning", "revoke"): "revoke_bootstrap_key",
    ("knowledge bases", "create"): "create_knowledge_base",
    ("knowledge bases", "list_workspace"): "list_knowledge_bases",
    ("knowledge bases", "get"): "get_knowledge_base",
    ("knowledge bases", "update"): "update_knowledge_base",
    ("knowledge bases", "delete"): "delete_knowledge_base",
    ("knowledge bases", "retrieval"): "get_retrieval_config",
    ("knowledge bases", "replace_retrieval"): "replace_retrieval_config",
    ("knowledge bases", "indexing"): "get_indexing_config",
    ("knowledge bases", "publish_index_config"): "publish_indexing_config",
    ("knowledge bases", "indexing_history"): "list_indexing_profiles",
    ("knowledge bases", "indexing_profile"): "get_indexing_profile",
    ("documents", "upload"): "upload_document",
    ("documents", "list_documents"): "list_documents",
    ("documents", "get"): "get_document",
    ("documents", "delete"): "delete_document",
    ("documents", "job"): "get_ingestion_job",
    ("documents", "reindex"): "reindex_document",
    ("evaluations", "create_dataset"): "create_evaluation_dataset",
    ("evaluations", "list_datasets"): "list_evaluation_datasets",
    ("evaluations", "publish_version"): "publish_evaluation_dataset_version",
    ("evaluations", "read_version"): "get_evaluation_dataset_version",
    ("evaluations", "run_evaluation"): "run_evaluation",
    ("evaluations", "list_reports"): "list_evaluation_reports",
    ("evaluations", "read_report"): "get_evaluation_report",
    ("evaluations", "export_report"): "export_evaluation_report",
    ("evaluations", "create_run"): "create_evaluation_run",
    ("evaluations", "list_runs"): "list_evaluation_runs",
    ("evaluations", "read_run"): "get_evaluation_run",
    ("retrieval", "retrieve"): "retrieve",
    ("retrieval", "generate"): "generate_answer",
    ("health", "liveness"): "get_liveness",
    ("health", "readiness"): "get_readiness",
}


def operation_id(route: APIRoute) -> str:
    key = (str(route.tags[0]) if route.tags else "", route.name)
    try:
        return _OPERATION_IDS[key]
    except KeyError:
        raise LookupError(f"Add an OpenAPI operation ID for route {key}") from None


def render(app: FastAPI) -> str:
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Export the OpenAPI contract")
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--check", action="store_true", help="Fail if the file is out of date"
    )
    arguments = parser.parse_args()

    from pydantic import SecretStr

    from knowledge_engine.core.config import DatabaseSettings
    from knowledge_engine.identity.config import AuthSettings
    from knowledge_engine.main import create_app

    # The schema does not depend on deployment settings, and no connection is
    # opened, so placeholder settings suffice.
    app = create_app(
        DatabaseSettings(password=SecretStr("unused")),
        AuthSettings(
            issuer="https://issuer.invalid/",
            audience="knowledge-engine",
            jwks_url="https://issuer.invalid/jwks",
        ),
    )
    contract = render(app)
    if arguments.check:
        current = arguments.output.read_text() if arguments.output.exists() else ""
        if current != contract:
            print(
                f"{arguments.output} is out of date; run make openapi",
                file=sys.stderr,
            )
            return 1
        return 0
    arguments.output.write_text(contract)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
