# ADR 0020: Per-credential rate limits and Prometheus metrics

## Status

Accepted

## Context

Any SaaS backend or agent holding a service key can call the API in a loop.
Retrieval, generation, evaluations, and ingestion run models, so a single
credential can saturate the shared CPU or a paid provider. Operators also
had no way to see request rates, error rates, or where retrieval time goes.

## Decision

Every authenticated request draws from a per-credential `requests` bucket.
Requests to `retrieve`, `generate_answer`, `run_evaluation`,
`upload_document`, and `reindex_document` also draw from a smaller `model`
bucket. Humans are limited by user, service accounts by key, so an
overlapping rotation does not share a budget. Limits are fixed one-minute
windows, 600 and 60 requests by default.

The check runs inside the authentication dependency, after the credential
is verified. Unauthenticated requests are not counted, so an attacker cannot
exhaust someone else's budget with a guessed identifier. A refused request
gets `429` with `Retry-After`; every limited response carries
`RateLimit-Limit`, `RateLimit-Remaining`, and `RateLimit-Reset`.

Counters live in Redis when `KE_RATE_LIMIT_REDIS_URL` is set, so every API
replica shares them, and in process memory otherwise. When Redis fails, the
request proceeds: the failure is logged and counted in
`ke_rate_limit_backend_errors_total`. Limits protect capacity, not
authorization, so an outage of the counter store should not take the API
down.

`prometheus-client` records request counts and latency by method, route
template, and status, retrieval and generation stage latency, and refused
requests. Labels never carry workspace, user, or credential values, and
routes are recorded by template, so cardinality stays bounded. `/metrics`
is served only when `KE_METRICS_TOKEN` is set, and the scraper must send it
as a Bearer token.

## Consequences

- Fixed windows allow up to twice the limit across a window boundary. A
  sliding window would cost more Redis calls for little practical gain.
- Without Redis, each API process has its own counters, so N replicas allow
  N times the limit. Production deployments with replicas should set
  `KE_RATE_LIMIT_REDIS_URL`.
- Limits are global defaults, not per workspace or per plan. Integrators
  that need tiers can put a gateway in front of the API.
- Metrics are per process. With several Uvicorn workers in one container,
  each worker must be scraped separately or the multiprocess mode of
  `prometheus-client` configured; the default image runs one worker.
- Worker and Celery task metrics are out of scope.
