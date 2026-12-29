"""Per-credential request limits in fixed one-minute windows.

Counters live in Redis when KE_RATE_LIMIT_REDIS_URL is set, so every API
replica shares them, and in process memory otherwise. If Redis fails, the
request is allowed and the failure is logged and counted: an unavailable
counter store should not take the API down.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

import redis
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from knowledge_engine.core.metrics import RATE_LIMIT_ERRORS, RATE_LIMITED

logger = logging.getLogger(__name__)

type Bucket = Literal["requests", "model"]

WINDOW_SECONDS = 60
# Operations that run models or ingestion also draw from the "model" bucket.
MODEL_OPERATIONS = frozenset(
    {
        "retrieve",
        "generate_answer",
        "run_evaluation",
        "create_evaluation_run",
        "upload_document",
        "reindex_document",
    }
)


class RateLimitSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KE_RATE_LIMIT_", hide_input_in_errors=True
    )

    enabled: bool = True
    redis_url: SecretStr | None = None
    requests_per_minute: int = Field(default=600, ge=1, le=1_000_000)
    model_requests_per_minute: int = Field(default=60, ge=1, le=1_000_000)

    @field_validator("redis_url", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if value == "" else value


class CounterUnavailable(Exception):
    pass


class WindowCounter(Protocol):
    def increment(self, key: str, ttl_seconds: int) -> int:
        """Add one to the key and return the new count."""
        ...


class MemoryCounter:
    """Counters for a single process, dropped once their window has passed."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._counts: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()

    def increment(self, key: str, ttl_seconds: int) -> int:
        now = self._clock()
        with self._lock:
            if len(self._counts) > 10_000:
                self._counts = {k: v for k, v in self._counts.items() if v[0] > now}
            expires, count = self._counts.get(key, (now + ttl_seconds, 0))
            if expires <= now:
                expires, count = now + ttl_seconds, 0
            self._counts[key] = (expires, count + 1)
            return count + 1


class RedisCounter:
    """Counters shared by every replica through one Redis server."""

    def __init__(self, client: redis.Redis) -> None:
        self._client = client

    def increment(self, key: str, ttl_seconds: int) -> int:
        try:
            pipeline = self._client.pipeline(transaction=True)
            pipeline.incr(key)
            pipeline.expire(key, ttl_seconds, nx=True)
            # redis-py leaves Pipeline.execute unannotated.
            count, _ = pipeline.execute()  # type: ignore[no-untyped-call]
        except redis.RedisError:
            raise CounterUnavailable from None
        return int(count)


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int


class RateLimiter:
    def __init__(
        self,
        counter: WindowCounter,
        limits: dict[Bucket, int],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._counter = counter
        self._limits = limits
        self._clock = clock

    def check(self, subject: str, bucket: Bucket) -> Decision:
        """Count one request for the subject and decide whether it may proceed."""
        now = self._clock()
        window = int(now // WINDOW_SECONDS)
        reset = WINDOW_SECONDS - int(now % WINDOW_SECONDS)
        limit = self._limits[bucket]
        try:
            count = self._counter.increment(
                f"ke:rate:{bucket}:{subject}:{window}", WINDOW_SECONDS * 2
            )
        except CounterUnavailable:
            RATE_LIMIT_ERRORS.inc()
            logger.warning("Rate limit store unavailable; allowing the request")
            return Decision(True, limit, limit, reset)
        if count > limit:
            RATE_LIMITED.labels(bucket).inc()
            return Decision(False, limit, 0, reset)
        return Decision(True, limit, limit - count, reset)


def create_rate_limiter(settings: RateLimitSettings) -> RateLimiter | None:
    if not settings.enabled:
        return None
    counter: WindowCounter
    if settings.redis_url is not None:
        client = redis.Redis.from_url(
            settings.redis_url.get_secret_value(),
            socket_timeout=0.25,
            socket_connect_timeout=0.25,
        )
        counter = RedisCounter(client)
    else:
        counter = MemoryCounter()
    return RateLimiter(
        counter,
        {
            "requests": settings.requests_per_minute,
            "model": settings.model_requests_per_minute,
        },
    )
