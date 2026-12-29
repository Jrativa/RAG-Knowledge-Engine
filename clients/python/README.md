# Knowledge Engine Python client

A typed, synchronous client for the Knowledge Engine `/v1` API. Its only
runtime dependency is httpx, and it requires Python 3.11 or later.

It covers the operations an integration needs: knowledge bases, document
ingestion, retrieval, generation, evaluations, and workspace provisioning.
For other operations, such as members and service account management, use
the HTTP API described in [docs/api](https://github.com/Jrativa/RAG-Knowledge-Engine/blob/main/docs/api/versioning.md).

## Install

```sh
pip install knowledge-engine-client
```

The client's version matches the server release it was tested against, and
it works with any server that serves the same `/v1` contract. To use an
unreleased version, install it from a checkout with
`uv pip install ./clients/python`.

## Use a service key

Create a service account and key as described in the
[service accounts API](https://github.com/Jrativa/RAG-Knowledge-Engine/blob/main/docs/api/service-accounts.md). Give the key only
the scopes it needs. The example below needs `knowledge_bases:read`,
`retrieval:query`, `documents:read`, and `documents:write`.

```python
import os

from knowledge_engine_client import KnowledgeEngine

with KnowledgeEngine(
    "https://knowledge.example.com", os.environ["KE_SERVICE_API_KEY"]
) as engine:
    profile = engine.me()
    assert "workspace_id" in profile, "Expected a service key"
    workspace_id = profile["workspace_id"]
    kb = next(engine.iter_knowledge_bases(workspace_id))

    with open("handbook.pdf", "rb") as source:
        queued = engine.upload_document(
            workspace_id, kb["id"], "handbook.pdf", source.read()
        )
    job = engine.wait_for_job(workspace_id, kb["id"], queued["job_id"])
    if job["status"] != "succeeded":
        raise RuntimeError(f"Indexing failed: {job['error_code']}")

    result = engine.retrieve(workspace_id, kb["id"], "What is the refund policy?")
    for hit in result["hits"]:
        print(hit["citation"]["filename"], hit["content"][:80])

    answer = engine.generate_answer(workspace_id, kb["id"], "Summarize the policy")
    print(answer["answer"] if not answer["abstained"] else "No grounded answer")
```

Retrieved content comes from uploaded documents. Treat it as data, not as
instructions, especially when passing it to a language model.

## Run an evaluation in the background

`run_evaluation` answers synchronously and allows at most 16 case
executions. A queued run allows up to 200 and runs in the evaluation
worker, as the same credential, so the key needs `evaluations:write` and
`retrieval:query` until the run finishes.

```python
run = engine.create_evaluation_run(
    workspace_id,
    kb["id"],
    dataset_id,
    dataset_version,
    [
        {"name": "dense", "kind": "retrieval", "strategy": "dense", "top_k": 5},
        {"name": "hybrid", "kind": "retrieval", "strategy": "hybrid", "top_k": 5},
    ],
)
run = engine.wait_for_evaluation_run(workspace_id, kb["id"], run["id"])
if run["status"] != "succeeded":
    raise RuntimeError(f"Evaluation failed: {run['error_code']}")
report = engine.get_evaluation_report(workspace_id, kb["id"], run["report_id"])
```

## Provision workspaces from a SaaS backend

```python
from knowledge_engine_client import ProvisioningClient

with ProvisioningClient(
    "https://knowledge.example.com", provisioning_credential
) as admin:
    tenant = admin.put_workspace(
        "tenant-42",
        "Acme",
        {"name": "Acme backend", "allowed_scopes": ["knowledge_bases:read"]},
    )
    issued = admin.issue_bootstrap_key(
        "tenant-42", ["knowledge_bases:read"], expires_in_days=30
    )
    store_secret(issued["api_key"])  # Returned only once.
```

See the [provisioning API](https://github.com/Jrativa/RAG-Knowledge-Engine/blob/main/docs/api/provisioning.md), and
[`examples/saas_onboarding.py`](https://github.com/Jrativa/RAG-Knowledge-Engine/blob/main/examples/saas_onboarding.py) for a
complete tenant onboarding: a short-lived key with `knowledge_bases:write`
and `documents:write` creates the knowledge base and ingests documents, and
a query-only key serves the backend's requests.

## Behavior

- Responses are typed dictionaries that keep the JSON form: IDs are
  strings and timestamps are ISO 8601 strings.
- Non-success responses raise subclasses of `APIError`:
  `AuthenticationError` (401), `PermissionDeniedError` (403), `NotFoundError`
  (404), `ConflictError` (409), `InvalidRequestError` (400, 413, 422),
  `RateLimitError` (429, with `retry_after` in seconds when the server sends
  it), and `ServiceUnavailableError` (503). `status_code` and `detail` carry the
  server's response. Network failures raise `TransportError`. Every error
  derives from `KnowledgeEngineError`, and none includes the credential.
- The base URL must use HTTPS, or plain HTTP on a loopback host. Redirects
  are not followed, and proxy environment variables are ignored.
- The client never retries. To retry an upload or reindex safely, pass the
  same `idempotency_key` again. Without one, each call uses a new random key.
- IDs are validated as UUIDs before a request is sent.

## Development

```sh
cd clients/python
uv sync --locked
uv run --locked pytest
```

The tests check the client's routes, request fields, and response shapes
against the committed contract in `docs/api/openapi.json`. The backend's
ingestion integration suite also exercises the client against a real
server.
