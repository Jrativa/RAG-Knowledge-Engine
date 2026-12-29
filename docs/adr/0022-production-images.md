# ADR 0022: Production images and single-host Compose deployment

## Status

Accepted

## Context

The repository built a development image for Compose, with an optional
`UV_SYNC_GROUP` build argument that added PyTorch for local models. There
was no dashboard image, no deployment that ran the workers from published
images, and the development image no longer built after the Python client
became a development dependency through a relative path.

Local models need CPU PyTorch, which makes an image about 1.8 GB. Many
deployments use remote embedding and generation providers and never load
it.

## Decision

Publish two images:

- `knowledge-engine-backend` serves the API, migrations, the ingestion and
  evaluation workers, and the scheduler. The command chooses the role. A
  `-models` variant, built with `UV_SYNC_GROUP=--group=embeddings`, adds
  CPU PyTorch and sentence-transformers for the pinned local models. Both
  load models lazily, so the plain variant starts without them and reports
  the local encoder as unavailable.
- `knowledge-engine-web` serves the optional dashboard from the Next.js
  standalone output, configured at runtime by `KE_WEB_*` variables.

Both pin base images by digest, build in a separate stage, run as a fixed
non-root UID, and carry OCI labels for version and revision. The backend
compiles bytecode at build time and installs the frozen lockfile; CI checks
the lockfile with `--locked` separately, because that check needs the client
sources outside the image build context.

`compose.production.yaml` runs PostgreSQL, Redis, migrations, the API, both
workers, and the scheduler from those images. Application containers have
read-only root filesystems, a `/tmp` tmpfs, no Linux capabilities, and
`no-new-privileges`. Ports bind to 127.0.0.1 for a TLS reverse proxy. Redis
requires a password and persists the queue. The dashboard is a separate
overlay, `compose.production.web.yaml`, because Compose resolves required
variables even for services outside the active profiles. A
`bundled-storage` profile adds SeaweedFS for hosts without S3-compatible
storage.

The dashboard reaches the API over the private Compose network with
`KE_WEB_API_ALLOW_HTTP=true`, an explicit opt-in. HTTPS stays required
otherwise.

`make production-smoke` builds the images and starts the production stack
with test fixtures: an issuer on the Compose network and a stub embedding
provider. It checks the containers' UID and read-only filesystems, the
dashboard sign-in page, and a full flow through the API: ingestion through
object storage, retrieval, and a queued evaluation run. CI runs it for the
plain variant.

## Consequences

- One Compose host is the supported production topology for now. Scaling
  the API or workers means more replicas behind a proxy; Kubernetes
  manifests belong to a later phase.
- Operators choose between a small image with remote providers and a large
  one with local models. Mixed deployments can run the `-models` variant
  for the workers only with `KE_WORKER_IMAGE`.
- Base image digests must be updated deliberately to pick up security
  fixes.
- The dashboard image still runs one instance per deployment. Several
  instances need a shared `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY`.
