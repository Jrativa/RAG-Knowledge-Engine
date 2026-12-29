"""Prometheus metrics. Labels never carry tenant, user, or credential values.

Routes are recorded by their template, such as
/v1/workspaces/{workspace_id}, so label cardinality stays bounded.
"""

import hmac
from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter

from fastapi import FastAPI, Header, HTTPException, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from prometheus_client.core import REGISTRY as DEFAULT_REGISTRY
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)

REGISTRY: CollectorRegistry = DEFAULT_REGISTRY

HTTP_REQUESTS = Counter(
    "ke_http_requests_total",
    "HTTP requests by method, route template, and status code.",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "ke_http_request_duration_seconds",
    "HTTP request latency by method and route template.",
    ["method", "route"],
    buckets=_LATENCY_BUCKETS,
)
RETRIEVAL_STAGE = Histogram(
    "ke_retrieval_stage_duration_seconds",
    "Latency of retrieval and generation stages, including failures.",
    ["stage"],
    buckets=_LATENCY_BUCKETS,
)
RATE_LIMITED = Counter(
    "ke_rate_limited_total",
    "Requests refused because a credential exceeded a rate limit.",
    ["bucket"],
)
RATE_LIMIT_ERRORS = Counter(
    "ke_rate_limit_backend_errors_total",
    "Rate limit checks skipped because the counter store was unavailable.",
)


class MetricsSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KE_METRICS_", hide_input_in_errors=True
    )

    # Unset disables /metrics. Scrapers send it as a Bearer token.
    token: SecretStr | None = Field(default=None, min_length=32)

    @field_validator("token", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if value == "" else value


@contextmanager
def stage(name: str) -> Iterator[None]:
    """Time one retrieval or generation stage."""
    started = perf_counter()
    try:
        yield
    finally:
        RETRIEVAL_STAGE.labels(name).observe(perf_counter() - started)


class MetricsMiddleware:
    """Count and time every HTTP request by its route template."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = perf_counter()
        status = 500

        async def record_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, record_status)
        finally:
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            method = scope["method"] if scope["method"] in _METHODS else "OTHER"
            HTTP_REQUESTS.labels(method, route, str(status)).inc()
            HTTP_DURATION.labels(method, route).observe(perf_counter() - started)


def install_metrics(app: FastAPI, settings: MetricsSettings) -> None:
    """Record request metrics and, when a token is configured, serve /metrics."""
    app.add_middleware(MetricsMiddleware)
    if settings.token is None:
        return
    expected = f"Bearer {settings.token.get_secret_value()}".encode()

    @app.get("/metrics", include_in_schema=False, operation_id="get_metrics")
    def metrics(authorization: str = Header(default="")) -> Response:
        if not hmac.compare_digest(authorization.encode(), expected):
            raise HTTPException(
                status_code=401,
                detail="Unauthorized",
                headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
            )
        return Response(
            generate_latest(REGISTRY),
            media_type=CONTENT_TYPE_LATEST,
            headers={"Cache-Control": "no-store"},
        )
