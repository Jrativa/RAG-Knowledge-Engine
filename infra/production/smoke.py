"""Exercise a production Compose stack end to end through its public API.

Run by smoke.sh: sign in, create a workspace and knowledge base, ingest a
document through the ingestion worker and object storage, retrieve it, and
evaluate it through the evaluation worker.
"""

import argparse
import sys
import time
from typing import Any
from uuid import uuid4

import httpx

DOCUMENT = (
    b"Rotate service keys every ninety days. Revoke a leaked key at once and "
    b"issue a replacement before the old one expires."
)


def poll(read: Any, done: Any, what: str, timeout: float = 180.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if done(value):
            return value
        if time.monotonic() > deadline:
            raise SystemExit(f"{what} did not finish: {value}")
        time.sleep(1)


def expect(response: httpx.Response, status: int) -> Any:
    if response.status_code != status:
        raise SystemExit(
            f"{response.request.method} {response.request.url.path} returned "
            f"{response.status_code}, expected {status}: {response.text[:300]}"
        )
    return response.json() if response.content else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", required=True)
    parser.add_argument("--token-file", required=True)
    args = parser.parse_args()
    with open(args.token_file, encoding="ascii") as source:
        token = source.read().strip()

    with httpx.Client(
        base_url=args.api,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    ) as api:
        expect(httpx.get(f"{args.api}/v1/me"), 401)
        expect(api.get("/v1/me"), 200)
        workspace = expect(
            api.post("/v1/workspaces", json={"name": "Smoke", "type": "organization"}),
            201,
        )["id"]
        kb = expect(
            api.post(
                f"/v1/workspaces/{workspace}/knowledge-bases",
                json={
                    "name": "Handbook",
                    # The stub embedder configured in compose.smoke.yaml.
                    "indexing_config": {
                        "embedding_model_id": "stub-embedder",
                        "embedding_model_revision": "e2e",
                        "embedding_dimensions": 8,
                        "chunk_size": 400,
                        "chunk_overlap": 40,
                        "chunk_unit": "characters",
                    },
                    "retrieval_config": {"top_k": 5, "strategy": "hybrid"},
                },
            ),
            201,
        )["id"]
        base = f"/v1/workspaces/{workspace}/knowledge-bases/{kb}"

        queued = expect(
            api.post(
                f"{base}/documents",
                files={"file": ("rotation.txt", DOCUMENT, "text/plain")},
                headers={"Idempotency-Key": str(uuid4())},
            ),
            202,
        )
        job = poll(
            lambda: expect(api.get(f"{base}/jobs/{queued['job_id']}"), 200),
            lambda job: job["status"] in {"succeeded", "failed", "cancelled"},
            "Ingestion",
        )
        if job["status"] != "succeeded":
            raise SystemExit(f"Ingestion failed: {job['error_code']}")
        print("ingestion: succeeded")

        hits = expect(
            api.post(f"{base}/retrieve", json={"query": "rotate service keys"}), 200
        )["hits"]
        if not hits or hits[0]["citation"]["document_id"] != queued["document_id"]:
            raise SystemExit(f"Retrieval did not find the document: {hits}")
        print(f"retrieval: {len(hits)} hit(s)")

        dataset = expect(
            api.post(
                f"{base}/evaluation-datasets",
                json={
                    "name": "Smoke",
                    "document_ids": [queued["document_id"]],
                    "cases": [
                        {
                            "id": "rotate",
                            "query": "rotate service keys",
                            "relevance": {queued["document_id"]: 3},
                        }
                    ],
                },
            ),
            201,
        )
        run = expect(
            api.post(
                f"{base}/evaluation-runs",
                json={
                    "dataset_id": dataset["dataset_id"],
                    "dataset_version": 1,
                    "configurations": [
                        {"name": "hybrid", "kind": "retrieval", "strategy": "hybrid"}
                    ],
                },
            ),
            202,
        )
        run = poll(
            lambda: expect(api.get(f"{base}/evaluation-runs/{run['id']}"), 200),
            lambda run: run["status"] in {"succeeded", "failed"},
            "Evaluation run",
        )
        if run["status"] != "succeeded":
            raise SystemExit(f"Evaluation run failed: {run['error_code']}")
        expect(api.get(f"{base}/evaluations/{run['report_id']}"), 200)
        print("evaluation run: succeeded")

        # Metrics stay off without KE_METRICS_TOKEN.
        expect(httpx.get(f"{args.api}/metrics"), 404)
    return 0


if __name__ == "__main__":
    sys.exit(main())
