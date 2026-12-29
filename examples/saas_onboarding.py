"""Onboard a SaaS tenant into Knowledge Engine without a human account.

A SaaS backend holds one provisioning credential. For each of its tenants,
it:

1. provisions an organization workspace with a service account, keyed by
   the tenant's ID in the SaaS (safe to repeat);
2. issues a short-lived onboarding key, creates the tenant's knowledge
   base, and ingests its starter documents, then revokes that key;
3. issues a long-lived query key with read and retrieval scopes only and
   stores it for the backend's request path;
4. answers a first question with that query key.

Run it again with the same --tenant to add documents: workspace
provisioning and uploads are idempotent. Secrets are never printed: the
query key goes to --query-key-file with mode 600.

    uv run --project clients/python python examples/saas_onboarding.py \\
        --base-url https://knowledge.example.com \\
        --provisioning-credential-file provisioning.key \\
        --tenant acme --tenant-name "Acme Inc." \\
        --query-key-file acme.key \\
        --question "How do I rotate API keys?" docs/*.pdf

The knowledge base's embedding model must match the embedder the server
runs. The defaults are the pinned local model of the "-models" image; pass
--embedding-* for a remote provider.
"""

import argparse
import hashlib
import os
import sys
from pathlib import Path

from knowledge_engine_client import (
    KnowledgeEngine,
    KnowledgeEngineError,
    ProvisioningClient,
)
from knowledge_engine_client.types import KnowledgeBase, ServiceScope

KNOWLEDGE_BASE = "Help center"
ONBOARDING_SCOPES: list[ServiceScope] = [
    "knowledge_bases:read",
    "knowledge_bases:write",
    "documents:read",
    "documents:write",
]
QUERY_SCOPES: list[ServiceScope] = ["knowledge_bases:read", "retrieval:query"]


def find_or_create_knowledge_base(
    engine: KnowledgeEngine, workspace_id: str, args: argparse.Namespace
) -> KnowledgeBase:
    for kb in engine.iter_knowledge_bases(workspace_id):
        if kb["name"] == KNOWLEDGE_BASE:
            return kb
    return engine.create_knowledge_base(
        workspace_id,
        KNOWLEDGE_BASE,
        {
            "embedding_model_id": args.embedding_model,
            "embedding_model_revision": args.embedding_revision,
            "embedding_dimensions": args.embedding_dimensions,
            "chunk_size": args.chunk_size,
            "chunk_overlap": args.chunk_size // 10,
            "chunk_unit": "characters",
        },
        description=f"Documents for tenant {args.tenant}",
        retrieval_config={"top_k": 5, "strategy": "hybrid"},
    )


def ingest(
    engine: KnowledgeEngine, workspace_id: str, kb_id: str, sources: list[Path]
) -> None:
    for source in sources:
        content = source.read_bytes()
        # The same file always maps to the same key, so a rerun after a
        # timeout or crash never stores a second copy.
        key = hashlib.sha256(source.name.encode() + b"\0" + content).hexdigest()
        queued = engine.upload_document(
            workspace_id, kb_id, source.name, content, idempotency_key=key
        )
        job = engine.wait_for_job(workspace_id, kb_id, queued["job_id"])
        print(f"{source.name}: {job['status']}")
        if job["status"] != "succeeded":
            raise SystemExit(f"Indexing {source.name} failed: {job['error_code']}")


def store_secret(path: Path, value: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as target:
        target.write(value + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--provisioning-credential-file", required=True, type=Path)
    parser.add_argument("--tenant", required=True, help="The tenant's ID in the SaaS")
    parser.add_argument("--tenant-name", required=True)
    parser.add_argument("--query-key-file", required=True, type=Path)
    parser.add_argument("--question")
    parser.add_argument(
        "--embedding-model", default="sentence-transformers/all-MiniLM-L6-v2"
    )
    parser.add_argument(
        "--embedding-revision", default="c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
    )
    parser.add_argument("--embedding-dimensions", type=int, default=384)
    # Character chunks must fit the embedder's token window: at most 254 for
    # the local model, and KE_EMBEDDING_MAX_INPUT_TOKENS for a remote one.
    parser.add_argument("--chunk-size", type=int, default=250)
    parser.add_argument("documents", nargs="*", type=Path)
    args = parser.parse_args()
    credential = args.provisioning_credential_file.read_text("ascii").strip()

    try:
        with ProvisioningClient(args.base_url, credential) as admin:
            tenant = admin.put_workspace(
                args.tenant,
                args.tenant_name,
                {
                    "name": "SaaS backend",
                    "allowed_scopes": sorted({*ONBOARDING_SCOPES, *QUERY_SCOPES}),
                },
            )
            workspace_id = tenant["workspace_id"]
            onboarding = admin.issue_bootstrap_key(
                args.tenant, ONBOARDING_SCOPES, expires_in_days=1
            )
            try:
                with KnowledgeEngine(args.base_url, onboarding["api_key"]) as engine:
                    kb = find_or_create_knowledge_base(engine, workspace_id, args)
                    ingest(engine, workspace_id, kb["id"], args.documents)
            finally:
                admin.revoke_bootstrap_key(args.tenant, onboarding["key"]["id"])
            query = admin.issue_bootstrap_key(
                args.tenant, QUERY_SCOPES, expires_in_days=90
            )
        store_secret(args.query_key_file, query["api_key"])
        print(f"workspace {workspace_id}, knowledge base {kb['id']}")
        print(f"query key {query['key']['id']} stored in {args.query_key_file}")

        if args.question:
            with KnowledgeEngine(args.base_url, query["api_key"]) as engine:
                result = engine.retrieve(workspace_id, kb["id"], args.question)
            # Print citations only: document text stays out of logs.
            for rank, hit in enumerate(result["hits"], start=1):
                print(f"{rank}. {hit['citation']['filename']}")
    except KnowledgeEngineError as error:
        print(f"Onboarding failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
