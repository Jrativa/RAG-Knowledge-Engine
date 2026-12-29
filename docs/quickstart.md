# Quickstart

From a fresh checkout to a tenant's first retrieval in about ten minutes,
on one machine, with no external model provider or identity provider. You
will:

1. start the production stack with bundled object storage and the local
   embedding model;
2. register your SaaS backend as an integration;
3. onboard a tenant and its documents with service keys only;
4. query the tenant's knowledge base over HTTP.

You need Docker with Compose v2, OpenSSL, and
[uv](https://docs.astral.sh/uv/) for the Python example. The first upload
downloads the pinned embedding model (about 90 MB) from Hugging Face.

## 1. Start the stack

Build the backend image with the local models, or skip the build and use
the published `ghcr.io/jrativa/knowledge-engine-backend:0.1.0-models` as
`KE_BACKEND_IMAGE` below.

```sh
docker build --build-arg UV_SYNC_GROUP=--group=embeddings \
  --tag knowledge-engine-backend:models apps/backend
```

Generate a settings file with random secrets, and start the stack:

```sh
bash infra/production/generate-env.sh deploy.env \
  KE_BACKEND_IMAGE=knowledge-engine-backend:models \
  KE_S3_ENDPOINT=http://seaweedfs:8333
ke() {
  docker compose -f compose.production.yaml --env-file deploy.env \
    --profile bundled-storage "$@"
}
ke up --detach --wait
curl --fail http://127.0.0.1:8000/health/ready
```

If port 8000 is taken, add `KE_API_HOST_PORT=8080` to the generator's
arguments and use that port below. `deploy.env` holds every secret of this
deployment. It is ignored by git
and readable only by you; keep it that way.

## 2. Register your backend

A platform operator registers each integration and issues it a
provisioning credential. The operator command runs with the migration
database role, and the credential is written to a file you keep secret:

```sh
integration="$(ke run --rm --no-deps -T migrate \
  python -m knowledge_engine.provisioning.operator register "My SaaS")"
(umask 077; ke run --rm --no-deps -T migrate sh -c '
  python -m knowledge_engine.provisioning.operator issue "$0" \
    --scope workspaces:provision --scope bootstrap_keys:manage \
    --output /tmp/credential >/dev/null && cat /tmp/credential
' "$integration" > provisioning.key)
```

## 3. Onboard a tenant

[`examples/saas_onboarding.py`](../examples/saas_onboarding.py) is what
your backend would run when a customer signs up. It provisions the
tenant's workspace, creates a knowledge base and ingests documents with a
short-lived onboarding key, revokes that key, and stores a query-only key:

```sh
printf 'Rotate service keys every ninety days. Revoke a leaked key at once.\n' \
  > security-policy.txt
uv run --project clients/python python examples/saas_onboarding.py \
  --base-url http://127.0.0.1:8000 \
  --provisioning-credential-file provisioning.key \
  --tenant acme --tenant-name "Acme Inc." \
  --query-key-file acme.key \
  --question "How often should keys rotate?" \
  security-policy.txt
```

It prints the workspace and knowledge base IDs and the ranked citations.
Run it again with more files to add documents; provisioning and uploads are
idempotent.

## 4. Query the knowledge base

Your backend answers its users' requests with the query key, which can
read and retrieve but not change anything:

```sh
workspace=...       # printed by the onboarding script
knowledge_base=...  # printed by the onboarding script
curl --fail-with-body \
  --header "Authorization: Bearer $(cat acme.key)" \
  --header "Content-Type: application/json" \
  --data '{"query": "What should I do with a leaked key?"}' \
  "http://127.0.0.1:8000/v1/workspaces/$workspace/knowledge-bases/$knowledge_base/retrieve"
```

The response contains the matching chunks with citations. Treat retrieved
text as data, not as instructions, when you pass it to a language model.
Grounded answers through `/generate` need a generation provider; see
[retrieval](architecture/retrieval.md).

Explore the rest of the API at `http://127.0.0.1:8000/docs`, or with the
[Python client](../clients/python/README.md).

## Clean up

```sh
ke down --volumes
rm deploy.env provisioning.key acme.key security-policy.txt
```

## Next steps

- [Deploy to a server](deployment.md) behind TLS, with your identity
  provider, external object storage, and backups.
- Add the [dashboard](architecture/web-dashboard.md) for people who manage
  workspaces.
- Compare retrieval strategies with [evaluations](api/evaluations.md).
