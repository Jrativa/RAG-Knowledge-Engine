# Run document ingestion locally

Bring up the optional ingestion services after configuring a
[human issuer](../security/local-human-identity.md). A fresh database will
create a worker login when `KE_INGESTION_WORKER_PASSWORD` is set. Put separate
random hex values for that variable, `KE_REDIS_PASSWORD`, `KE_S3_ACCESS_KEY`,
and `KE_S3_SECRET_KEY` in your existing local `.env` file without printing
them. Set `KE_S3_BUCKET=knowledge-engine` for the example below.

```sh
docker compose -f compose.yaml -f compose.ingestion.yaml \
  -f compose.seaweedfs.yaml up --build --wait
```

This starts SeaweedFS and Redis on the Compose network. For a private
existing bucket, omit `-f compose.seaweedfs.yaml`, set the bucket and
region, and set `KE_S3_ENDPOINT` to an HTTPS endpoint for a compatible
provider. Leave the endpoint blank for AWS S3. Grant the API write access
and the worker read/delete access under the bucket's `sources/` prefix.
Use separate scoped S3 credentials when deploying the processes
independently. Configure bucket lifecycle for retained versions if your
provider enables versioning. The worker deletes the live source key.

The worker image installs CPU Torch and downloads pinned model artifacts
to its cache on first use. A cold worker needs network access to the
Hugging Face model registry. Populate the same cache before running
offline. With the local model, source and chunk text are processed locally. The default Compose
file continues to support identity, workspaces, and knowledge bases
without these ingestion services.

## Enable the worker on an existing database

The bootstrap script only runs on a fresh PostgreSQL volume. Start the
existing `db` service and open an administrative session.

```sh
docker compose up -d db
docker compose exec db psql -U ke_bootstrap -d knowledge_engine
```

Run these commands and supply the password configured for the worker
when prompted. If 0008 has already run, also run the second block before
starting the worker. The second block grants the same privileges that
the migration installs when the role exists.

```sql
SELECT 'CREATE ROLE ke_ingestion_worker NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ke_ingestion_worker') \gexec
ALTER ROLE ke_ingestion_worker LOGIN;
\password ke_ingestion_worker
GRANT CONNECT ON DATABASE knowledge_engine TO ke_ingestion_worker;
GRANT USAGE ON SCHEMA knowledge_engine TO ke_ingestion_worker;
```

```sql
GRANT EXECUTE ON FUNCTION
    knowledge_engine.ingestion_dispatch(uuid),
    knowledge_engine.ingestion_dispatch_ack(uuid, uuid),
    knowledge_engine.ingestion_claim(uuid, uuid),
    knowledge_engine.ingestion_finish(uuid, uuid, jsonb, text, boolean)
TO ke_ingestion_worker;
```

Exit with `\q`, then run the ingestion Compose command above.

## Upload and verify a document

Run the following in Bash with a valid human `ACCESS_TOKEN` and
`WORKSPACE_ID` for a workspace where the caller can create knowledge bases.
The example uses `jq` and `openssl`.

```sh
base="http://127.0.0.1:8000/v1/workspaces/$WORKSPACE_ID/knowledge-bases"
kb_id=$(curl --fail-with-body --silent --show-error "$base" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "Document ingestion example",
    "indexing_config": {
      "embedding_model_id": "sentence-transformers/all-MiniLM-L6-v2",
      "embedding_model_revision": "c9745ed1d9f207416be6d2e6f8de32d1f16199bf",
      "embedding_dimensions": 384,
      "chunk_size": 128,
      "chunk_overlap": 16
    }
  }' | jq -er .id)
scope="$base/$kb_id"
sample=$(mktemp --suffix=.txt)
printf 'Knowledge Engine indexes documents within a workspace.\n' > "$sample"
upload_key=$(openssl rand -hex 16)
accepted=$(curl --fail-with-body --silent --show-error "$scope/documents" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Idempotency-Key: $upload_key" \
  -F "file=@$sample;filename=example.txt")
unlink "$sample"
document_id=$(jq -er .document_id <<< "$accepted")
job_id=$(jq -er .job_id <<< "$accepted")

curl --fail-with-body --silent --show-error "$scope/jobs/$job_id" \
  -H "Authorization: Bearer $ACCESS_TOKEN" | jq .
```

The job moves through `queued` and `running` to `succeeded` or `failed`.
Poll the job again after the worker runs. A cold model cache increases
the first job's latency. A successful job sets the document state to
`ready` and the successful job UUID as `current_generation`.

```sh
curl --fail-with-body --silent --show-error "$scope/documents/$document_id" \
  -H "Authorization: Bearer $ACCESS_TOKEN" | jq .

curl --fail-with-body --silent --show-error -X POST \
  "$scope/documents/$document_id/reindex" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Idempotency-Key: $(openssl rand -hex 16)" | jq .

curl --fail-with-body --silent --show-error -X DELETE \
  "$scope/documents/$document_id" \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

The [model revision](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/c9745ed1d9f207416be6d2e6f8de32d1f16199bf)
uses 384 dimensions. The adapter accepts chunks up to 254 tokens to
leave room for its two special tokens. Content is limited to one
million extracted characters and 2,048 chunks per document. The local
Compose worker runs one process at a time with a 2 GiB container memory limit. Index
processing retries transient failures up to five attempts. The outbox
keeps deletion jobs until cleanup succeeds. Completed indexing jobs
remain visible until their document is deleted.

## Remote embedding models

Set `KE_EMBEDDING_PROVIDER` to `ollama` or `openai_compatible`, along with
the endpoint, model, revision label, dimensions, and `max_input_tokens`
settings listed in `.env.example`. The ingestion overlay passes them to
both the API and the worker. A profile runs on the remote model only if
its model ID, revision, and dimensions match these settings exactly. It
must also set `"chunk_unit": "characters"` with a `chunk_size` no larger
than `max_input_tokens`. Uploads to any other profile return 422. Chunks
and queries are sent to the endpoint, so keep it private or review the
provider's data retention. Oversized inputs are rejected, never truncated.
See [ADR 0016](../adr/0016-remote-embeddings-and-character-chunks.md).

Run `make integration-ingestion` to exercise a disposable pgvector
database, SeaweedFS, and Redis with a deterministic embedding model.
See the [API contract](../api/documents.md) and
[ingestion design](../adr/0008-document-ingestion.md).
