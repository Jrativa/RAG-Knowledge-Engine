# Deploying Knowledge Engine

This guide runs Knowledge Engine on one Linux host with Docker Compose,
behind a TLS reverse proxy. It covers configuration, identity, storage,
models, the first tenant, monitoring, backups, upgrades, and secret
rotation. Try the [quickstart](quickstart.md) first to see the pieces on
your machine.

## Topology

`compose.production.yaml` runs, from two images:

| Service | Role | Database role |
| --- | --- | --- |
| `db` | PostgreSQL 17 with pgvector | bootstrap superuser, never used by the application |
| `migrate` | Applies migrations before anything else starts, then exits | `ke_migrate` |
| `api` | The `/v1` REST API | `ke_runtime` |
| `ingestion-worker` | Parses, chunks, and embeds documents | `ke_ingestion_worker` |
| `evaluation-worker` | Runs queued evaluations as their requester | `ke_runtime` |
| `scheduler` | Publishes the ingestion outbox and due evaluation runs. Run exactly one | none |
| `redis` | Celery queue (database 0) and shared rate limit counters (database 1) | none |
| `web` | Optional dashboard, in `compose.production.web.yaml` | none |
| `seaweedfs` | Optional S3-compatible storage, profile `bundled-storage` | none |

Application containers run as a fixed non-root user with read-only root
filesystems, no Linux capabilities, and `no-new-privileges`. The API and
dashboard publish ports on 127.0.0.1 only. PostgreSQL and Redis publish
none. See [ADR 0022](adr/0022-production-images.md).

Plan for 2 CPUs and 4 GB of memory with remote model providers, and 4 CPUs
and 8 GB with the local models: each process that embeds or reranks loads
its own copy. The database holds chunk text and vectors, so size its disk
for your corpus.

## 1. Choose the images

| Image | Use |
| --- | --- |
| `knowledge-engine-backend:<version>` | API, migrations, workers, scheduler with remote embedding and generation providers |
| `knowledge-engine-backend:<version>-models` | The same, plus CPU PyTorch and the pinned local embedding, query, and reranking models |
| `knowledge-engine-web:<version>` | The dashboard |

Set `KE_BACKEND_IMAGE`, and optionally `KE_API_IMAGE` and `KE_WORKER_IMAGE`
to run the `-models` variant only where models load. Images are published
for `linux/amd64` and `linux/arm64` under `ghcr.io/jrativa/`, tagged with
the full version (`0.1.0`) and the minor series (`0.1`). Pin images by digest
(`image@sha256:...`) in production, so a moved tag cannot change what runs.

Each published image carries an SBOM and signed build provenance. Before
deploying a digest, check that it was built from this repository's release
workflow:

```sh
gh attestation verify oci://ghcr.io/jrativa/knowledge-engine-backend:0.1.0 \
  --owner jrativa
docker buildx imagetools inspect ghcr.io/jrativa/knowledge-engine-backend:0.1.0 \
  --format '{{ json .SBOM }}' > sbom.json
```
To build from source instead:

```sh
docker build --tag knowledge-engine-backend:local apps/backend
docker build --build-arg UV_SYNC_GROUP=--group=embeddings \
  --tag knowledge-engine-backend:local-models apps/backend
docker build --tag knowledge-engine-web:local apps/web
```

## 2. Create the settings file

```sh
bash infra/production/generate-env.sh deploy.env \
  KE_BACKEND_IMAGE=ghcr.io/jrativa/knowledge-engine-backend:0.1.0
```

The generator copies [`deploy.env.example`](../deploy.env.example), fills
every password and secret with a random value, and writes the file with
mode 600. Review each remaining setting. Keep `deploy.env` out of version
control and readable only by the deploying user. Back it up separately
from data backups: restoring a database needs its role passwords.

Compose reads `deploy.env` and passes each container only the settings it
needs. Anyone who can run `docker` on the host can read them; treat Docker
access as root access.

## 3. Object storage

Uploaded sources are stored in a private S3 bucket. For AWS S3 or another
provider, leave `KE_S3_ENDPOINT` empty (AWS) or set it to the provider's
HTTPS endpoint, and set the bucket, region, and keys. Then:

- block all public access to the bucket and enable default encryption;
- give the access key only `s3:GetObject`, `s3:PutObject`, and
  `s3:DeleteObject` on objects in that bucket;
- enable versioning or replication if you need to restore deleted sources.

Hosts without S3 can use the `bundled-storage` profile with
`KE_S3_ENDPOINT=http://seaweedfs:8333`. Its data lives in the
`object-data` volume, which you must back up yourself.

## 4. Models and providers

The API and the workers must agree on the embedding model, so both read the
same `KE_EMBEDDING_*` settings. Knowledge bases record their model ID,
revision, and dimensions, and uploads are rejected unless the running
embedder matches.

- With the `-models` image and `KE_EMBEDDING_PROVIDER=none`, knowledge
  bases use the pinned `sentence-transformers/all-MiniLM-L6-v2` model, and
  the models are downloaded into the `model-cache` volume on first use.
- With `ollama` or `openai_compatible`, set the endpoint, model, revision
  label, dimensions, and `KE_EMBEDDING_MAX_INPUT_TOKENS`. Character chunks
  must fit that token window.

Generation (`/generate`) and query rewriting need `KE_GENERATION_*` and
`KE_REWRITE_*`. With a remote provider, document excerpts and questions
leave the host: choose a provider whose data handling fits your tenants'
agreements. See [retrieval](architecture/retrieval.md) for every setting.

## 5. Human sign-in

Service keys need no identity provider. For people, through the API or the
dashboard, configure an OpenID Connect issuer that meets the
[human identity requirements](architecture/human-identity.md): RS256
access tokens with `typ` `at+jwt`, a dedicated API audience, and the
`ke_token_kind=human` claim reserved for end-user flows. Set
`KE_AUTH_ISSUER`, `KE_AUTH_AUDIENCE`, and `KE_AUTH_JWKS_URL`.

Enrollment is closed by default. Set `KE_AUTH_ALLOW_JIT=true` only if the
issuer already restricts who can sign in to this audience; otherwise enroll
people with the migration role as in the
[local walkthrough](security/local-human-identity.md).

For the dashboard, register a client with the redirect URI
`https://<dashboard host>/auth/callback`, and set `KE_WEB_PUBLIC_URL` to that
origin and the `KE_WEB_OIDC_*` settings. See
[dashboard configuration](architecture/web-dashboard.md#configuration).

## 6. TLS reverse proxy

Only the proxy should accept outside connections. A minimal
[Caddy](https://caddyserver.com/) configuration, which obtains
certificates automatically:

```caddyfile
api.example.com {
	request_body {
		max_size 11MB
	}
	# Prometheus scrapes the API from the host or a private network.
	@metrics path /metrics
	respond @metrics 404
	reverse_proxy 127.0.0.1:8000
}

knowledge.example.com {
	reverse_proxy 127.0.0.1:3000
}
```

Uploads are limited to 10 MiB, so the body limit leaves room for form
encoding. With another proxy, forward the `Host` header to the dashboard,
allow `/generate` responses to take as long as your provider's timeout,
and keep `/metrics` private. Firewall every other port.

## 7. Start and verify

```sh
ke() {
  docker compose -f compose.production.yaml --env-file deploy.env "$@"
}
# Add: -f compose.production.web.yaml for the dashboard,
#      --profile bundled-storage for SeaweedFS.
ke up --detach --wait
curl --fail https://api.example.com/health/ready
```

`migrate` runs before the API and workers start, and the stack waits for
the API's readiness check. To test a build before deploying it, run
`make production-smoke`, which exercises the same Compose file end to end.

## 8. The first tenant

Register each integration and issue it a provisioning credential with the
operator command. It uses the migration role and writes the credential to
a file, never to the terminal:

```sh
integration="$(ke run --rm --no-deps -T migrate \
  python -m knowledge_engine.provisioning.operator register "My SaaS")"
(umask 077; ke run --rm --no-deps -T migrate sh -c '
  python -m knowledge_engine.provisioning.operator issue "$0" \
    --scope workspaces:provision --scope bootstrap_keys:manage \
    --expires-in-days 30 --output /tmp/credential >/dev/null &&
  cat /tmp/credential
' "$integration" > provisioning.key)
```

Move the credential into your backend's secret store, then delete the
file. [`examples/saas_onboarding.py`](../examples/saas_onboarding.py) shows
the onboarding a backend runs per tenant, and the
[provisioning API](api/provisioning.md) the underlying routes. Human
organizations can instead start from the dashboard.

## 9. Monitoring

- `GET /health/live` reports the process; `GET /health/ready` also checks
  the database. Compose restarts containers that exit.
- Set `KE_METRICS_TOKEN` to at least 32 random characters to serve
  Prometheus metrics at `/metrics` with that Bearer token. See
  [operations](architecture/operations.md) for the metrics and rate limits.
- Logs go to Docker's `json-file` driver, rotated at 5 × 20 MB per
  container. They omit credentials and document text; ship them with your
  usual collector.

## 10. Backups and restore

Back up the database, the object storage, and `deploy.env`. Redis holds
only queue messages and rate limit counters: the database outbox publishes
pending ingestion jobs and queued evaluation runs again after a loss.

Dump the database daily, and before every upgrade:

```sh
ke exec -T db pg_dump --username ke_bootstrap --dbname knowledge_engine \
  --format custom > "knowledge-engine-$(date +%F).dump"
```

The dump contains every tenant's document text and credential digests.
Encrypt it and store it away from the host. Back up object storage with
bucket versioning or replication, or, for the bundled storage, a snapshot
of the `object-data` volume taken at the same time.

To restore onto an empty deployment that uses the same `deploy.env`:

```sh
ke up --detach --wait db
ke exec -T db pg_restore --username ke_bootstrap --dbname knowledge_engine \
  --clean --if-exists --exit-on-error < knowledge-engine-2026-01-31.dump
ke up --detach --wait
```

The bootstrap script recreates the roles from `deploy.env` on the new
volume, and the restore keeps object ownership, so row level security
policies and functions behave as before. Practice the restore regularly.

## 11. Upgrades

1. Read the changelog for the target version.
2. Take a database backup.
3. Change the image tags or digests in `deploy.env`.
4. Run `ke pull` and `ke up --detach --wait`.

`migrate` applies new migrations before the API and workers restart. Do not
downgrade with Alembic in production: restore the backup taken before the
upgrade and the previous images instead. Rebuild or update base image
digests regularly to pick up operating system fixes.

## 12. Secret rotation

| Secret | Rotation |
| --- | --- |
| Database role passwords | `ke exec db psql --username ke_bootstrap --dbname knowledge_engine -c '\password ke_runtime'` (or another role), then update `deploy.env` and run `ke up --detach --wait`. The bootstrap variables only apply to a new volume |
| `KE_REDIS_PASSWORD` | Update `deploy.env` and run `ke up --detach --wait`. Queued messages survive in the append-only file |
| S3 keys | Create a second key at the provider, update `deploy.env`, run `ke up --detach --wait`, then delete the old key |
| `KE_WEB_SESSION_SECRET` | Update and restart the dashboard. Everyone is signed out |
| `KE_METRICS_TOKEN` | Update it in `deploy.env` and in Prometheus together |
| Service keys | Issue a new key, deploy it, then revoke the old one. Keys expire after at most 90 days |
| Provisioning credentials | `operator issue` a new credential, deploy it, then `operator revoke` the old one |
| Signing keys of your issuer | Publish the new key in the JWKS before use. The API caches keys for five minutes |

Revoke a leaked service key or provisioning credential at once: the next
request fails. Report vulnerabilities as described in
[SECURITY.md](../SECURITY.md).

## Limits

- One host. Running more API replicas behind the proxy works, because
  state lives in PostgreSQL and Redis, but the Compose file does not do
  it for you. Keep exactly one `scheduler`.
- One dashboard instance, unless every instance shares
  `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY`.
- Rate limits apply per credential, not per workspace.
