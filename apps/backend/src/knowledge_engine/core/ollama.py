from time import monotonic
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings

_MAX_RESPONSE_BYTES = 65_536


class OllamaSettings(BaseSettings):
    ollama_url: str = ""
    ollama_model: str = Field(default="", max_length=128)

    @field_validator("ollama_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if not value:
            return value
        endpoint = urlsplit(value)
        if (
            endpoint.scheme not in {"http", "https"}
            or not endpoint.hostname
            or endpoint.path not in {"", "/"}
            or endpoint.username
            or endpoint.password
            or endpoint.query
            or endpoint.fragment
        ):
            raise ValueError("Specify an HTTP origin for Ollama")
        return value.rstrip("/")


class _Message(BaseModel):
    content: str


class _ChatReply(BaseModel):
    message: _Message
    done: bool


class OllamaUnavailable(Exception):
    pass


def ollama_chat(url: str, payload: dict[str, object]) -> str:
    data = bytearray()
    deadline = monotonic() + 30
    with httpx.stream(
        "POST",
        url,
        json=payload,
        timeout=httpx.Timeout(30.0, connect=3.0),
        trust_env=False,
    ) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > _MAX_RESPONSE_BYTES or monotonic() >= deadline:
                raise OllamaUnavailable
    reply = _ChatReply.model_validate_json(data)
    if not reply.done:
        raise OllamaUnavailable
    return reply.message.content
