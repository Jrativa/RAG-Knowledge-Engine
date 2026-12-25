"""Chat completions client for any server implementing the OpenAI API shape.

This covers hosted APIs and self-hosted servers such as vLLM, LM Studio,
llama.cpp and LocalAI. No vendor SDK is required.
"""

from typing import Self

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings

from knowledge_engine.core.http import (
    ResponseTooLarge,
    is_loopback,
    post_json_bounded,
    validate_origin,
)
from knowledge_engine.core.ollama import token_usage
from knowledge_engine.core.usage import ProviderResult


class OpenAICompatibleSettings(BaseSettings):
    openai_base_url: str = ""
    openai_model: str = Field(default="", max_length=128)
    openai_api_key: SecretStr | None = None

    @field_validator("openai_base_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if not value:
            return value
        try:
            return validate_origin(value, allow_path=True)
        except ValueError:
            raise ValueError(
                "Specify an HTTP base URL such as https://host/v1"
            ) from None

    @field_validator("openai_api_key", mode="before")
    @classmethod
    def empty_key_is_unset(cls, value: object) -> object:
        # Compose passes unset variables as empty strings.
        return None if value == "" else value

    @model_validator(mode="after")
    def protect_api_key(self) -> Self:
        if (
            self.openai_api_key is not None
            and self.openai_base_url.startswith("http://")
            and not is_loopback(self.openai_base_url)
        ):
            raise ValueError("Send an API key only over HTTPS or to a loopback host")
        return self

    @property
    def configured(self) -> bool:
        return bool(self.openai_base_url and self.openai_model)


class _Message(BaseModel):
    content: str


class _Choice(BaseModel):
    message: _Message
    finish_reason: str | None = None


class _Usage(BaseModel):
    prompt_tokens: object = None
    completion_tokens: object = None


class _Completion(BaseModel):
    choices: list[_Choice] = Field(min_length=1)
    usage: _Usage | None = None


class OpenAICompatibleUnavailable(Exception):
    pass


def openai_chat(
    settings: OpenAICompatibleSettings,
    messages: list[dict[str, str]],
    schema_name: str,
    schema: dict[str, object],
    max_tokens: int,
) -> ProviderResult[str]:
    headers = (
        {"Authorization": f"Bearer {settings.openai_api_key.get_secret_value()}"}
        if settings.openai_api_key is not None
        else None
    )
    payload: dict[str, object] = {
        "model": settings.openai_model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": max_tokens,
        "stream": False,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "schema": schema},
        },
    }
    try:
        data = post_json_bounded(
            f"{settings.openai_base_url}/chat/completions", payload, headers
        )
    except ResponseTooLarge:
        raise OpenAICompatibleUnavailable from None
    reply = _Completion.model_validate_json(data)
    choice = reply.choices[0]
    if choice.finish_reason != "stop":
        # A truncated or filtered completion is not a usable answer.
        raise OpenAICompatibleUnavailable
    usage = (
        token_usage(reply.usage.prompt_tokens, reply.usage.completion_tokens)
        if reply.usage is not None
        else None
    )
    return ProviderResult(choice.message.content, usage)
