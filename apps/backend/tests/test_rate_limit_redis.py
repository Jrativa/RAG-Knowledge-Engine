"""Shared rate limits against the disposable Redis from integration-operations."""

import os
from uuid import uuid4

import pytest
from pydantic import SecretStr

from knowledge_engine.core.rate_limit import (
    RateLimitSettings,
    RedisCounter,
    create_rate_limiter,
)

pytestmark = [pytest.mark.integration, pytest.mark.operations_integration]


@pytest.fixture
def settings() -> RateLimitSettings:
    url = os.environ.get("KE_RATE_LIMIT_REDIS_URL")
    if not url:
        pytest.fail("Run through make integration-operations")
    return RateLimitSettings(
        redis_url=SecretStr(url), requests_per_minute=3, model_requests_per_minute=1
    )


def test_replicas_share_one_counter(settings: RateLimitSettings) -> None:
    first, second = create_rate_limiter(settings), create_rate_limiter(settings)
    assert first is not None and second is not None
    subject = f"service:{uuid4()}"
    decisions = [
        limiter.check(subject, "requests") for limiter in (first, second, first, second)
    ]
    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.remaining for d in decisions] == [2, 1, 0, 0]
    # Another credential and the model bucket count separately.
    assert second.check(f"service:{uuid4()}", "requests").allowed
    assert first.check(subject, "model").allowed
    assert not second.check(subject, "model").allowed


def test_keys_expire(settings: RateLimitSettings) -> None:
    limiter = create_rate_limiter(settings)
    assert limiter is not None
    counter = limiter._counter
    assert isinstance(counter, RedisCounter)
    subject = f"human:{uuid4()}"
    limiter.check(subject, "requests")
    client = counter._client
    keys = list(client.scan_iter(match=f"ke:rate:requests:{subject}:*"))
    assert len(keys) == 1
    ttl = client.ttl(keys[0])
    assert isinstance(ttl, int) and 60 < ttl <= 120


def test_an_unreachable_redis_allows_requests() -> None:
    limiter = create_rate_limiter(
        RateLimitSettings(
            redis_url=SecretStr("redis://:wrong@127.0.0.1:1/0"), requests_per_minute=1
        )
    )
    assert limiter is not None
    assert all(limiter.check("human:x", "requests").allowed for _ in range(3))
