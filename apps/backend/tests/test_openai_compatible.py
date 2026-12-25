import json
from collections.abc import Callable, Iterator
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from knowledge_engine.core.http import MAX_RESPONSE_BYTES
from knowledge_engine.core.openai_compatible import OpenAICompatibleSettings
from knowledge_engine.core.usage import TokenUsage
from knowledge_engine.generation.ollama import OllamaGenerator
from knowledge_engine.generation.openai_compatible import OpenAICompatibleGenerator
from knowledge_engine.generation.providers import GenerationSettings, create_generator
from knowledge_engine.generation.service import GenerationUnavailable, generate_answer
from knowledge_engine.retrieval.models import (
    Citation,
    RetrievalResult,
    RetrievalUnavailable,
    SearchHit,
)
from knowledge_engine.retrieval.rewrite import (
    OpenAICompatibleQueryRewriter,
    RewriteSettings,
    create_rewriter,
)
from knowledge_engine.retrieval.service import _rewrite

_BASE_URL = "https://models.example.test/v1"
_SECRET = "test-provider-secret"
type Handler = Callable[[httpx.Request], httpx.Response]


def _hit() -> SearchHit:
    citation = Citation("observed", uuid4(), uuid4(), 1, 0, "policy.txt", "text/plain")
    return SearchHit(citation, "This is a quoted passage.", 0.5)


def _settings(**overrides: Any) -> OpenAICompatibleSettings:
    values: dict[str, Any] = {
        "openai_base_url": _BASE_URL,
        "openai_model": "test-model",
        "openai_api_key": SecretStr(_SECRET),
        **overrides,
    }
    return OpenAICompatibleSettings(**values)


def _completion(
    content: str, *, finish_reason: str = "stop", usage: object = None
) -> dict[str, object]:
    body: dict[str, object] = {
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ]
    }
    if usage is not None:
        body["usage"] = usage
    return body


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Handler]]:
    """Route httpx.stream to a mock handler and forbid proxy settings."""
    handlers: list[Handler] = []

    def reply(request: httpx.Request) -> httpx.Response:
        return handlers[0](request)

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:

        def stream(method: str, url: str, **kwargs: Any) -> Any:
            assert kwargs.pop("trust_env") is False
            return client.stream(method, url, **kwargs)

        monkeypatch.setattr(httpx, "stream", stream)
        yield handlers


_ANSWER = json.dumps({"answer": "A quoted passage.", "citation_ids": ["observed"]})


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"prompt_tokens": 22, "completion_tokens": 7}, TokenUsage(22, 7)),
        ({"prompt_tokens": 22}, None),
        ({"prompt_tokens": True, "completion_tokens": 7}, None),
        ({"prompt_tokens": 22, "completion_tokens": -1}, None),
        (None, None),
    ],
)
def test_generator_sends_structured_evidence_and_reads_usage(
    provider: list[Handler], usage: object, expected: TokenUsage | None
) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url == f"{_BASE_URL}/chat/completions"
        assert request.headers["authorization"] == f"Bearer {_SECRET}"
        payload = json.loads(request.content)
        assert payload["model"] == "test-model"
        assert payload["temperature"] == 0 and payload["stream"] is False
        assert "tools" not in payload
        assert payload["response_format"]["type"] == "json_schema"
        schema = payload["response_format"]["json_schema"]["schema"]
        assert set(schema["required"]) == {"answer", "citation_ids"}
        assert "untrusted data" in payload["messages"][0]["content"]
        assert json.loads(payload["messages"][1]["content"]) == {
            "question": "What does the source say?",
            "evidence": [{"id": "observed", "text": "This is a quoted passage."}],
        }
        return httpx.Response(200, json=_completion(_ANSWER, usage=usage))

    provider.append(reply)
    result = OpenAICompatibleGenerator(_settings()).answer_with_usage(
        "What does the source say?", [_hit()]
    )
    assert result.value.citation_ids == ["observed"]
    assert result.usage == expected


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"error": "unavailable"}),
        httpx.Response(401, json={"error": "invalid key"}),
        httpx.Response(200, json=_completion(_ANSWER, finish_reason="length")),
        httpx.Response(200, json=_completion(_ANSWER, finish_reason="content_filter")),
        httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1)),
    ],
)
def test_generator_unavailable_on_failed_or_incomplete_responses(
    provider: list[Handler], response: httpx.Response
) -> None:
    provider.append(lambda _request: response)
    with pytest.raises(GenerationUnavailable):
        OpenAICompatibleGenerator(_settings()).answer("question", [_hit()])


def test_invalid_answer_body_becomes_an_abstention(provider: list[Handler]) -> None:
    provider.append(
        lambda _request: httpx.Response(200, json=_completion('{"answer": 3}'))
    )
    hit = _hit()
    retrieval = RetrievalResult(
        uuid4(), uuid4(), "dense", None, None, 1, None, [hit], "dense", "none", None
    )
    answer = generate_answer(
        OpenAICompatibleGenerator(_settings()), "question", retrieval
    )
    assert answer.abstained and answer.citations == []
    assert answer.generation_model == "test-model"


def test_rewriter_sends_only_the_question_and_validates_the_reply(
    provider: list[Handler],
) -> None:
    question = "How do I rotate my API key?"
    replies = iter(['{"query":"rotate API key"}', '{"query":"ok","extra":"x"}'])

    def reply(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["response_format"]["json_schema"]["schema"]["required"] == [
            "query"
        ]
        assert json.loads(payload["messages"][1]["content"]) == {"question": question}
        return httpx.Response(
            200,
            json=_completion(
                next(replies), usage={"prompt_tokens": 10, "completion_tokens": 5}
            ),
        )

    provider.append(reply)
    rewriter = OpenAICompatibleQueryRewriter(_settings())
    usage: list[TokenUsage | None] = []
    assert _rewrite(rewriter, question, usage.append) == "rotate API key"
    assert usage == [TokenUsage(10, 5)]
    with pytest.raises(RetrievalUnavailable):
        _rewrite(rewriter, question)


def test_no_authorization_header_without_a_key(provider: list[Handler]) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        return httpx.Response(200, json=_completion(_ANSWER))

    provider.append(reply)
    local = _settings(openai_base_url="http://127.0.0.1:8000/v1", openai_api_key=None)
    assert OpenAICompatibleGenerator(local).answer("q", [_hit()]).answer


@pytest.mark.parametrize(
    "url",
    [
        "ftp://models.example.test/v1",
        "https://user:pass@models.example.test/v1",
        "https://models.example.test/v1?key=value",
        "https://models.example.test/v1#fragment",
        "models.example.test/v1",
    ],
)
def test_settings_reject_unsafe_base_urls(url: str) -> None:
    with pytest.raises(ValidationError):
        _settings(openai_base_url=url)


def test_settings_keep_api_keys_off_plain_http_remotes() -> None:
    with pytest.raises(ValidationError):
        _settings(openai_base_url="http://models.example.test/v1")
    assert _settings(openai_base_url="http://localhost:8000/v1").configured
    assert _settings(
        openai_base_url="http://models.example.test/v1", openai_api_key=None
    ).configured
    assert _SECRET not in repr(_settings())
    unset = _settings(
        openai_base_url="http://models.example.test/v1", openai_api_key=""
    )
    assert unset.openai_api_key is None


def test_factories_select_the_configured_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for prefix in ("KE_GENERATION_", "KE_REWRITE_"):
        for suffix in (
            "PROVIDER",
            "OLLAMA_URL",
            "OLLAMA_MODEL",
            "OPENAI_BASE_URL",
            "OPENAI_MODEL",
            "OPENAI_API_KEY",
        ):
            monkeypatch.delenv(prefix + suffix, raising=False)
    assert create_generator(GenerationSettings()) is None

    monkeypatch.setenv("KE_GENERATION_OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("KE_GENERATION_OLLAMA_MODEL", "local-model")
    assert isinstance(create_generator(GenerationSettings()), OllamaGenerator)

    monkeypatch.setenv("KE_GENERATION_PROVIDER", "openai_compatible")
    assert create_generator(GenerationSettings()) is None
    monkeypatch.setenv("KE_GENERATION_OPENAI_BASE_URL", _BASE_URL)
    monkeypatch.setenv("KE_GENERATION_OPENAI_MODEL", "hosted-model")
    monkeypatch.setenv("KE_GENERATION_OPENAI_API_KEY", _SECRET)
    generator = create_generator(GenerationSettings())
    assert isinstance(generator, OpenAICompatibleGenerator)
    assert generator.model == "hosted-model"

    monkeypatch.setenv("KE_REWRITE_PROVIDER", "openai_compatible")
    monkeypatch.setenv("KE_REWRITE_OPENAI_BASE_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv("KE_REWRITE_OPENAI_MODEL", "rewrite-model")
    assert isinstance(create_rewriter(RewriteSettings()), OpenAICompatibleQueryRewriter)
    monkeypatch.setenv("KE_GENERATION_PROVIDER", "unknown")
    with pytest.raises(ValidationError):
        GenerationSettings()
