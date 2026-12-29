"""Errors raised by the client. None of them include credentials."""

from typing import Any


class KnowledgeEngineError(Exception):
    """Base class for every error raised by this client."""


class TransportError(KnowledgeEngineError):
    """The server could not be reached or did not answer in time."""


class APIError(KnowledgeEngineError):
    """The server answered with an unsuccessful HTTP status."""

    def __init__(self, status_code: int, detail: Any) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"HTTP {status_code}: {detail}")


class AuthenticationError(APIError):
    """401: the credential is missing, invalid, expired, or revoked."""


class PermissionDeniedError(APIError):
    """403: the credential lacks the role or scope for this operation."""


class NotFoundError(APIError):
    """404: the resource does not exist or is outside the credential's workspace."""


class ConflictError(APIError):
    """409: an idempotency, duplicate, or concurrent-change conflict."""


class InvalidRequestError(APIError):
    """400, 413, or 422: the server rejected the request as invalid."""


class RateLimitError(APIError):
    """429: the credential exceeded a rate limit. Retry after retry_after seconds."""

    def __init__(
        self, status_code: int, detail: Any, retry_after: int | None = None
    ) -> None:
        super().__init__(status_code, detail)
        self.retry_after = retry_after


class ServiceUnavailableError(APIError):
    """503: a dependency such as storage or a model provider is unavailable."""


_BY_STATUS: dict[int, type[APIError]] = {
    400: InvalidRequestError,
    401: AuthenticationError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    413: InvalidRequestError,
    422: InvalidRequestError,
    503: ServiceUnavailableError,
}


def error_for(
    status_code: int, detail: Any, retry_after: str | None = None
) -> APIError:
    if status_code == 429:
        seconds = int(retry_after) if retry_after and retry_after.isdigit() else None
        return RateLimitError(status_code, detail, seconds)
    return _BY_STATUS.get(status_code, APIError)(status_code, detail)
