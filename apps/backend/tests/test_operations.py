"""Rate limiting and Prometheus metrics, without external services."""

from typing import Annotated, Any, cast
from uuid import UUID, uuid4

import pytest
import redis
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from jwt import PyJWK
from pydantic import SecretStr
from sqlalchemy import Engine
from test_identity import AUDIENCE, ISSUER, JWKS_URL, mint
from test_identity import key_pair as key_pair

from knowledge_engine.core.metrics import REGISTRY, MetricsSettings, stage
from knowledge_engine.core.rate_limit import (
    CounterUnavailable,
    MemoryCounter,
    RateLimiter,
    RateLimitSettings,
    RedisCounter,
    create_rate_limiter,
)
from knowledge_engine.identity import routes
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.principal import (
    HumanPrincipal,
    Principal,
    VerifiedHuman,
)
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.main import create_app


def sample(name: str, labels: dict[str, str] | None = None) -> float:
    return REGISTRY.get_sample_value(name, labels or {}) or 0.0


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_memory_counter_expires_windows() -> None:
    clock = Clock(1000.0)
    counter = MemoryCounter(clock)
    assert [counter.increment("a", 60) for _ in range(3)] == [1, 2, 3]
    assert counter.increment("b", 60) == 1
    clock.now += 60
    assert counter.increment("a", 60) == 1


def test_limiter_counts_per_subject_and_window() -> None:
    clock = Clock(125.0)
    limiter = RateLimiter(MemoryCounter(), {"requests": 2, "model": 1}, clock)
    first = limiter.check("human:a", "requests")
    assert (first.allowed, first.limit, first.remaining, first.reset_seconds) == (
        True,
        2,
        1,
        55,
    )
    assert limiter.check("human:a", "requests").remaining == 0
    before = sample("ke_rate_limited_total", {"bucket": "requests"})
    denied = limiter.check("human:a", "requests")
    assert (denied.allowed, denied.remaining) == (False, 0)
    assert sample("ke_rate_limited_total", {"bucket": "requests"}) == before + 1
    # Other subjects and buckets have their own counters.
    assert limiter.check("human:b", "requests").allowed
    assert limiter.check("human:a", "model").allowed
    # A new window starts a new count.
    clock.now = 180.0
    assert limiter.check("human:a", "requests").allowed


def test_limiter_allows_requests_when_the_store_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Broken:
        def increment(self, key: str, ttl_seconds: int) -> int:
            raise CounterUnavailable

    before = sample("ke_rate_limit_backend_errors_total")
    decision = RateLimiter(Broken(), {"requests": 1, "model": 1}).check(
        "service:k", "requests"
    )
    assert decision.allowed
    assert sample("ke_rate_limit_backend_errors_total") == before + 1
    assert "Rate limit store unavailable" in caplog.text


class FakePipeline:
    def __init__(self, store: dict[str, int], fail: bool) -> None:
        self.store, self.fail = store, fail
        self.calls: list[tuple[str, Any]] = []

    def incr(self, key: str) -> None:
        self.calls.append(("incr", key))

    def expire(self, key: str, ttl: int, *, nx: bool) -> None:
        self.calls.append(("expire", (key, ttl, nx)))

    def execute(self) -> list[object]:
        if self.fail:
            raise redis.ConnectionError("redis://:secret@host")
        key = self.calls[0][1]
        self.store[key] = self.store.get(key, 0) + 1
        return [self.store[key], True]


class FakeRedis:
    def __init__(self, fail: bool = False) -> None:
        self.store: dict[str, int] = {}
        self.fail = fail
        self.pipelines: list[FakePipeline] = []

    def pipeline(self, *, transaction: bool) -> FakePipeline:
        assert transaction
        pipeline = FakePipeline(self.store, self.fail)
        self.pipelines.append(pipeline)
        return pipeline


def test_redis_counter_increments_with_an_expiry() -> None:
    client = FakeRedis()
    counter = RedisCounter(cast(redis.Redis, client))
    assert counter.increment("ke:rate:x", 120) == 1
    assert counter.increment("ke:rate:x", 120) == 2
    assert client.pipelines[0].calls == [
        ("incr", "ke:rate:x"),
        ("expire", ("ke:rate:x", 120, True)),
    ]
    with pytest.raises(CounterUnavailable) as raised:
        RedisCounter(cast(redis.Redis, FakeRedis(fail=True))).increment("k", 1)
    assert "secret" not in str(raised.value)


def test_empty_settings_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KE_RATE_LIMIT_REDIS_URL", "")
    monkeypatch.setenv("KE_METRICS_TOKEN", "")
    assert RateLimitSettings().redis_url is None
    assert MetricsSettings().token is None
    with pytest.raises(ValueError):
        MetricsSettings(token=SecretStr("short"))


def test_rate_limiter_factory_selects_the_store() -> None:
    assert create_rate_limiter(RateLimitSettings(enabled=False)) is None
    memory = create_rate_limiter(RateLimitSettings())
    assert memory is not None and isinstance(memory._counter, MemoryCounter)
    shared = create_rate_limiter(
        RateLimitSettings(redis_url="redis://:password@127.0.0.1:6379/0")
    )
    assert shared is not None and isinstance(shared._counter, RedisCounter)


@pytest.fixture
def humans(
    monkeypatch: pytest.MonkeyPatch, key_pair: tuple[RSAPrivateKey, PyJWK]
) -> dict[str, dict[str, str]]:
    """Bearer headers for two people whose tokens resolve without a database."""

    async def keys(_cache: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    users: dict[str, UUID] = {}

    def resolve(
        _engine: Engine, identity: VerifiedHuman, *, allow_jit: bool
    ) -> HumanPrincipal:
        user = users.setdefault(identity.subject, uuid4())
        return HumanPrincipal(user, identity.email, identity.display_name)

    monkeypatch.setattr(JwksCache, "_fetch_keys", keys)
    monkeypatch.setattr(routes, "resolve_human", resolve)
    monkeypatch.setenv("KE_DB_PASSWORD", "test-password")
    return {
        name: {"Authorization": "Bearer " + mint(key_pair[0], claims={"sub": name})}
        for name in ("ada", "bob")
    }


AUTH = AuthSettings(issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL)


def test_requests_over_the_limit_get_429_with_retry_after(
    humans: dict[str, dict[str, str]],
) -> None:
    app = create_app(
        auth_settings=AUTH,
        rate_limit_settings=RateLimitSettings(requests_per_minute=2),
    )
    with TestClient(app) as client:
        first = client.get("/v1/me", headers=humans["ada"])
        assert first.status_code == 200
        assert first.headers["RateLimit-Limit"] == "2"
        assert first.headers["RateLimit-Remaining"] == "1"
        assert 1 <= int(first.headers["RateLimit-Reset"]) <= 60
        assert client.get("/v1/me", headers=humans["ada"]).status_code == 200
        limited = client.get("/v1/me", headers=humans["ada"])
        assert limited.status_code == 429
        assert limited.json() == {"detail": "Rate limit exceeded"}
        assert 1 <= int(limited.headers["Retry-After"]) <= 60
        assert limited.headers["Cache-Control"] == "no-store"
        # Limits are per credential, and failed authentication is not counted.
        assert client.get("/v1/me", headers=humans["bob"]).status_code == 200
        assert client.get("/v1/me").status_code == 401
        openapi = client.get("/openapi.json").json()
    assert "429" in openapi["paths"]["/v1/me"]["get"]["responses"]


def test_model_operations_draw_from_a_smaller_bucket(
    humans: dict[str, dict[str, str]],
) -> None:
    limiter = create_rate_limiter(
        RateLimitSettings(requests_per_minute=10, model_requests_per_minute=1)
    )
    authenticate = routes.create_principal_authenticator(
        cast(Engine, None), AUTH, limiter
    )
    app = FastAPI(generate_unique_id_function=lambda route: route.name)

    @app.post("/retrieve", name="retrieve")
    def retrieve(principal: Annotated[Principal, Depends(authenticate)]) -> str:
        return "ok"

    @app.get("/read", name="read")
    def read(principal: Annotated[Principal, Depends(authenticate)]) -> str:
        return "ok"

    assert isinstance(app.routes[-1], APIRoute)
    with TestClient(app) as client:
        assert client.post("/retrieve", headers=humans["ada"]).status_code == 200
        limited = client.post("/retrieve", headers=humans["ada"])
        assert limited.status_code == 429
        assert limited.headers["RateLimit-Limit"] == "1"
        # Ordinary reads still pass under the general bucket.
        assert client.get("/read", headers=humans["ada"]).status_code == 200


def test_metrics_are_disabled_without_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KE_DB_PASSWORD", "test-password")
    with TestClient(create_app()) as client:
        assert client.get("/metrics").status_code == 404
        assert "/metrics" not in client.get("/openapi.json").json()["paths"]


def test_metrics_use_route_templates_and_require_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KE_DB_PASSWORD", "test-password")
    token = "m" * 40
    workspace = uuid4()
    app = create_app(metrics_settings=MetricsSettings(token=token))
    with TestClient(app) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get(f"/v1/workspaces/{workspace}").status_code == 401
        assert client.get("/no/such/path").status_code == 404
        assert client.get("/metrics").status_code == 401
        wrong = client.get("/metrics", headers={"Authorization": "Bearer nope"})
        assert wrong.status_code == 401
        response = client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    assert 'route="/health/live",status="200"' in body
    assert 'route="/v1/workspaces/{workspace_id}",status="401"' in body
    assert 'route="unmatched",status="404"' in body
    assert "ke_http_request_duration_seconds_bucket" in body
    assert str(workspace) not in body and token not in body


def test_stages_are_timed_even_when_they_fail() -> None:
    before = sample("ke_retrieval_stage_duration_seconds_count", {"stage": "probe"})
    with pytest.raises(RuntimeError), stage("probe"):
        raise RuntimeError("model down")
    after = sample("ke_retrieval_stage_duration_seconds_count", {"stage": "probe"})
    assert after == before + 1
