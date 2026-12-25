from time import monotonic
from urllib.parse import urlsplit

import httpx

MAX_RESPONSE_BYTES = 65_536
_TIMEOUT_SECONDS = 30.0


class ResponseTooLarge(Exception):
    """The provider response exceeded the size or time budget."""


def validate_origin(value: str, *, allow_path: bool) -> str:
    """Accept an HTTP(S) endpoint without credentials, query or fragment."""
    endpoint = urlsplit(value)
    if (
        endpoint.scheme not in {"http", "https"}
        or not endpoint.hostname
        or (not allow_path and endpoint.path not in {"", "/"})
        or endpoint.username
        or endpoint.password
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("Specify an HTTP endpoint without credentials")
    return value.rstrip("/")


def is_loopback(value: str) -> bool:
    return urlsplit(value).hostname in {"127.0.0.1", "::1", "localhost"}


def post_json_bounded(
    url: str,
    payload: dict[str, object],
    headers: dict[str, str] | None = None,
    *,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> bytes:
    """POST JSON and read a bounded response within a fixed deadline."""
    data = bytearray()
    deadline = monotonic() + _TIMEOUT_SECONDS
    with httpx.stream(
        "POST",
        url,
        json=payload,
        headers=headers,
        timeout=httpx.Timeout(_TIMEOUT_SECONDS, connect=3.0),
        trust_env=False,
    ) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > max_bytes or monotonic() >= deadline:
                raise ResponseTooLarge
    return bytes(data)
