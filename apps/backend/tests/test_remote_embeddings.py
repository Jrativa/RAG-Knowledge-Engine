import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from knowledge_engine.documents.processing import InvalidSource, ModelUnavailable
from knowledge_engine.documents.remote_embeddings import (
    EmbeddingSettings,
    RemoteEmbedder,
    create_remote_embedder,
)
from knowledge_engine.knowledge_bases.models import IndexingConfig
from knowledge_engine.retrieval.models import ModelIdentity, QueryExceedsTokenWindow
from knowledge_engine.retrieval.providers import DENSE_IDENTITY, RemoteQueryEncoder
from knowledge_engine.retrieval.service import Retrieval

_SECRET = "embedding-secret"
type Handler = Callable[[httpx.Request], httpx.Response]


def _openai(**overrides: Any) -> EmbeddingSettings:
    values: dict[str, Any] = {
        "provider": "openai_compatible",
        "openai_base_url": "https://embed.example.test/v1",
        "openai_model": "text-embedder",
        "openai_api_key": _SECRET,
        "revision": "2026-01",
        "dimensions": 3,
        "batch_size": 2,
        **overrides,
    }
    return EmbeddingSettings(**values)


def _ollama(**overrides: Any) -> EmbeddingSettings:
    values: dict[str, Any] = {
        "provider": "ollama",
        "ollama_url": "http://127.0.0.1:11434",
        "ollama_model": "nomic-embed-text",
        "revision": "v1.5",
        "dimensions": 3,
        **overrides,
    }
    return EmbeddingSettings(**values)


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Handler]]:
    handlers: list[Handler] = []

    def reply(request: httpx.Request) -> httpx.Response:
        return handlers[0](request)

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:

        def stream(method: str, url: str, **kwargs: Any) -> Any:
            assert kwargs.pop("trust_env") is False
            return client.stream(method, url, **kwargs)

        monkeypatch.setattr(httpx, "stream", stream)
        yield handlers


def test_openai_embeddings_batch_and_restore_input_order(
    provider: list[Handler],
) -> None:
    batches: list[list[str]] = []

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://embed.example.test/v1/embeddings"
        assert request.headers["authorization"] == f"Bearer {_SECRET}"
        payload = json.loads(request.content)
        assert payload["model"] == "text-embedder"
        assert payload["encoding_format"] == "float"
        batches.append(payload["input"])
        data = [
            {"index": index, "embedding": [float(len(text)), 0.0, 1.0]}
            for index, text in enumerate(payload["input"])
        ]
        return httpx.Response(200, json={"data": list(reversed(data))})

    provider.append(reply)
    vectors = RemoteEmbedder(_openai()).embed(["a", "bb", "ccc"])
    assert batches == [["a", "bb"], ["ccc"]]
    assert [vector[0] for vector in vectors] == [1.0, 2.0, 3.0]


def test_ollama_embeddings_refuse_truncation(provider: list[Handler]) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url == "http://127.0.0.1:11434/api/embed"
        payload = json.loads(request.content)
        assert payload == {
            "model": "nomic-embed-text",
            "input": ["chunk"],
            "truncate": False,
        }
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3]]})

    provider.append(reply)
    assert RemoteEmbedder(_ollama()).embed(["chunk"]) == [[0.1, 0.2, 0.3]]


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(400, json={"error": "input too long"}), InvalidSource),
        (httpx.Response(413, json={"error": "too large"}), InvalidSource),
        (httpx.Response(500, json={"error": "down"}), ModelUnavailable),
        (httpx.Response(401, json={"error": "bad key"}), ModelUnavailable),
        (httpx.Response(200, json={"data": []}), ModelUnavailable),
        (
            httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]}),
            ModelUnavailable,
        ),
        (
            httpx.Response(
                200, json={"data": [{"index": 3, "embedding": [1.0, 0.0, 0.0]}]}
            ),
            ModelUnavailable,
        ),
        (httpx.Response(200, content=b"not json"), ModelUnavailable),
    ],
)
def test_embedding_failures_are_classified(
    provider: list[Handler], response: httpx.Response, error: type[Exception]
) -> None:
    provider.append(lambda _request: response)
    with pytest.raises(error):
        RemoteEmbedder(_openai()).embed(["text"])


def test_connection_failures_are_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    def stream(*args: object, **kwargs: object) -> Any:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "stream", stream)
    with pytest.raises(ModelUnavailable):
        RemoteEmbedder(_ollama()).embed(["text"])


def test_query_encoder_maps_rejected_input_to_token_window(
    provider: list[Handler],
) -> None:
    provider.append(lambda _request: httpx.Response(400, json={"error": "long"}))
    encoder = RemoteQueryEncoder(RemoteEmbedder(_openai()))
    assert encoder.identity == ModelIdentity("text-embedder", "2026-01", 3)
    with pytest.raises(QueryExceedsTokenWindow):
        encoder.encode("question")


@pytest.mark.parametrize(
    "overrides",
    [
        {"revision": ""},
        {"dimensions": 0},
        {"openai_model": ""},
        {"openai_base_url": "http://embed.example.test/v1"},
    ],
)
def test_settings_require_a_complete_pinned_identity(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        _openai(**overrides)


def test_disabled_provider_creates_no_embedder() -> None:
    assert create_remote_embedder(EmbeddingSettings(provider="none")) is None
    assert isinstance(create_remote_embedder(_ollama()), RemoteEmbedder)


class _Encoder:
    def __init__(self, identity: ModelIdentity) -> None:
        self.identity = identity

    def encode(self, query: str) -> list[float]:
        return [1.0]


def test_retrieval_selects_the_encoder_for_the_profile_identity() -> None:
    local, remote = (
        _Encoder(DENSE_IDENTITY),
        _Encoder(ModelIdentity("text-embedder", "2026-01", 3)),
    )
    retrieval = Retrieval(None, None, [local, remote], None)  # type: ignore[arg-type]
    assert (
        retrieval.encoder_for(
            IndexingConfig("text-embedder", "2026-01", 3, 100, 0, "characters")
        )
        is remote
    )
    assert (
        retrieval.encoder_for(
            IndexingConfig(
                DENSE_IDENTITY.id, DENSE_IDENTITY.revision, 384, 128, 16, "tokens"
            )
        )
        is local
    )
    assert (
        retrieval.encoder_for(
            IndexingConfig("text-embedder", "2026-02", 3, 100, 0, "characters")
        )
        is None
    )
