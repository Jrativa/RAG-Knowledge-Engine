# Rate limits and metrics

See [ADR 0020](../adr/0020-rate-limits-and-metrics.md) for the reasoning.

## Rate limits

| Setting | Default | Meaning |
| --- | --- | --- |
| `KE_RATE_LIMIT_ENABLED` | `true` | Set `false` when a gateway already limits callers. |
| `KE_RATE_LIMIT_REQUESTS_PER_MINUTE` | `600` | Authenticated requests per credential. |
| `KE_RATE_LIMIT_MODEL_REQUESTS_PER_MINUTE` | `60` | Retrieval, generation, evaluation, upload, and reindex requests per credential. |
| `KE_RATE_LIMIT_REDIS_URL` | empty | Shared counters. Empty keeps counters in each process. |

The ingestion overlay sets `KE_RATE_LIMIT_REDIS_URL` to Redis database 1,
apart from the Celery queue in database 0. Counter keys look like
`ke:rate:<bucket>:<human|service>:<id>:<window>` and expire after two
windows. They hold identifiers, never credentials.

Clients receive:

```http
HTTP/1.1 429 Too Many Requests
Retry-After: 23
RateLimit-Limit: 60
RateLimit-Remaining: 0
RateLimit-Reset: 23

{"detail": "Rate limit exceeded"}
```

The Python client raises `RateLimitError` with `retry_after` in seconds.

## Metrics

Set `KE_METRICS_TOKEN` to at least 32 random characters, for example
`openssl rand -hex 32`, and point Prometheus at the API:

```yaml
scrape_configs:
  - job_name: knowledge-engine
    metrics_path: /metrics
    authorization:
      credentials_file: /etc/prometheus/knowledge-engine-token
    static_configs:
      - targets: ["api:8000"]
```

| Metric | Labels |
| --- | --- |
| `ke_http_requests_total` | `method`, `route`, `status` |
| `ke_http_request_duration_seconds` | `method`, `route` |
| `ke_retrieval_stage_duration_seconds` | `stage`: `rewrite`, `encode`, `search_dense`, `search_lexical`, `search_hybrid`, `rerank`, `generation` |
| `ke_rate_limited_total` | `bucket` |
| `ke_rate_limit_backend_errors_total` | none |

`route` is the path template, such as `/v1/workspaces/{workspace_id}`, or
`unmatched` for unknown paths. No label carries a workspace, user,
document, or credential value. Stage timings include failed calls, so a
slow provider that times out still shows up.

On Linux, process metrics such as CPU and memory come from the default
`prometheus-client` collectors.

## Verify

```sh
make check
make integration-operations   # shared counters against a disposable Redis
```
