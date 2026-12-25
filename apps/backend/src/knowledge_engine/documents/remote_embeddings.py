"""Embedding endpoints for Ollama and servers implementing the OpenAI API."""

from collections.abc import Sequence
from math import isfinite
from typing import Literal, Self

import httpx
from pydantic import BaseModel, Field, ValidationError, model_validator
from pydantic_settings import SettingsConfigDict

from knowledge_engine.core.http import ResponseTooLarge, post_json_bounded
from knowledge_engine.core.ollama import OllamaSettings
from knowledge_engine.core.openai_compatible import OpenAICompatibleSettings
from knowledge_engine.documents.processing import InvalidSource, ModelUnavailable
from knowledge_engine.retrieval.models import ModelIdentity

# Status codes that mean the server refused this input rather than failed.
_REJECTED_INPUT = {400, 413, 422}
_BYTES_PER_VALUE = 32


class EmbeddingSettings(OllamaSettings, OpenAICompatibleSettings):
    model_config = SettingsConfigDict(
        env_prefix="KE_EMBEDDING_", hide_input_in_errors=True
    )

    provider: Literal["none", "ollama", "openai_compatible"] = "none"
    # Hosted models have no immutable revision, so the operator pins a label.
    revision: str = Field(default="", max_length=255)
    dimensions: int = Field(default=0, ge=0, le=65536)
    max_input_tokens: int = Field(default=512, ge=1, le=65536)
    batch_size: int = Field(default=16, ge=1, le=256)

    @model_validator(mode="after")
    def require_identity(self) -> Self:
        if self.provider == "none":
            return self
        configured = (
            self.configured
            if self.provider == "openai_compatible"
            else bool(self.ollama_url and self.ollama_model)
        )
        if not configured or not self.revision.strip() or self.dimensions < 1:
            raise ValueError(
                "A remote embedding provider needs an endpoint, model, "
                "revision and dimensions"
            )
        return self


class _OpenAIItem(BaseModel):
    index: int
    embedding: list[float]


class _OpenAIEmbeddings(BaseModel):
    data: list[_OpenAIItem]


class _OllamaEmbeddings(BaseModel):
    embeddings: list[list[float]]


class RemoteEmbedder:
    """Embeds text in batches through one configured remote endpoint."""

    def __init__(self, settings: EmbeddingSettings) -> None:
        self.settings = settings
        model = (
            settings.openai_model
            if settings.provider == "openai_compatible"
            else settings.ollama_model
        )
        self.identity = ModelIdentity(model, settings.revision, settings.dimensions)
        self.max_input_tokens = settings.max_input_tokens

    def embed(self, texts: list[str]) -> Sequence[Sequence[float]]:
        vectors: list[list[float]] = []
        size = self.settings.batch_size
        for start in range(0, len(texts), size):
            vectors.extend(self._batch(texts[start : start + size]))
        return vectors

    def _batch(self, texts: list[str]) -> list[list[float]]:
        limit = 65_536 + len(texts) * self.settings.dimensions * _BYTES_PER_VALUE
        try:
            if self.settings.provider == "openai_compatible":
                vectors = self._openai(texts, limit)
            else:
                vectors = self._ollama(texts, limit)
        except httpx.HTTPStatusError as error:
            if error.response.status_code in _REJECTED_INPUT:
                raise InvalidSource("Embedding input rejected") from None
            raise ModelUnavailable("Embedding provider failed") from None
        except (httpx.HTTPError, ResponseTooLarge, ValidationError):
            raise ModelUnavailable("Embedding provider unavailable") from None
        if len(vectors) != len(texts) or any(
            len(vector) != self.settings.dimensions
            or not all(isfinite(value) for value in vector)
            for vector in vectors
        ):
            raise ModelUnavailable("Invalid embeddings")
        return vectors

    def _openai(self, texts: list[str], limit: int) -> list[list[float]]:
        settings = self.settings
        headers = (
            {"Authorization": f"Bearer {settings.openai_api_key.get_secret_value()}"}
            if settings.openai_api_key is not None
            else None
        )
        data = post_json_bounded(
            f"{settings.openai_base_url}/embeddings",
            {
                "model": settings.openai_model,
                "input": texts,
                "encoding_format": "float",
            },
            headers,
            max_bytes=limit,
        )
        items = sorted(
            _OpenAIEmbeddings.model_validate_json(data).data,
            key=lambda item: item.index,
        )
        if [item.index for item in items] != list(range(len(texts))):
            raise ModelUnavailable("Embedding order mismatch")
        return [item.embedding for item in items]

    def _ollama(self, texts: list[str], limit: int) -> list[list[float]]:
        data = post_json_bounded(
            f"{self.settings.ollama_url}/api/embed",
            # Fail rather than silently truncate a chunk beyond the window.
            {"model": self.settings.ollama_model, "input": texts, "truncate": False},
            max_bytes=limit,
        )
        return _OllamaEmbeddings.model_validate_json(data).embeddings


def create_remote_embedder(settings: EmbeddingSettings) -> RemoteEmbedder | None:
    return None if settings.provider == "none" else RemoteEmbedder(settings)
