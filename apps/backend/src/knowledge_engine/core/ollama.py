from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings

from knowledge_engine.core.http import (
    ResponseTooLarge,
    post_json_bounded,
    validate_origin,
)
from knowledge_engine.core.usage import ProviderResult, TokenUsage


class OllamaSettings(BaseSettings):
    ollama_url: str = ""
    ollama_model: str = Field(default="", max_length=128)

    @field_validator("ollama_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if not value:
            return value
        try:
            return validate_origin(value, allow_path=False)
        except ValueError:
            raise ValueError("Specify an HTTP origin for Ollama") from None


class _Message(BaseModel):
    content: str


class _ChatReply(BaseModel):
    message: _Message
    done: bool
    prompt_eval_count: object = None
    eval_count: object = None


class OllamaUnavailable(Exception):
    pass


def token_usage(prompt: object, output: object) -> TokenUsage | None:
    """Accept only plain, in-range integer counts reported by a provider."""
    if (
        type(prompt) is int
        and type(output) is int
        and 0 <= prompt <= 2**31 - 1
        and 0 <= output <= 2**31 - 1
    ):
        return TokenUsage(prompt, output)
    return None


def ollama_chat(url: str, payload: dict[str, object]) -> ProviderResult[str]:
    try:
        data = post_json_bounded(url, payload)
    except ResponseTooLarge:
        raise OllamaUnavailable from None
    reply = _ChatReply.model_validate_json(data)
    if not reply.done:
        raise OllamaUnavailable
    return ProviderResult(
        reply.message.content, token_usage(reply.prompt_eval_count, reply.eval_count)
    )
