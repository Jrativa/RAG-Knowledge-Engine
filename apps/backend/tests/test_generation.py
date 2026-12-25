import json
from typing import Any
from uuid import uuid4

import httpx
import pytest

from knowledge_engine.core.usage import TokenUsage
from knowledge_engine.generation.ollama import OllamaGenerator
from knowledge_engine.generation.providers import GenerationSettings
from knowledge_engine.generation.service import GenerationUnavailable
from knowledge_engine.retrieval.models import Citation, SearchHit


def _hit() -> SearchHit:
    citation = Citation("observed", uuid4(), uuid4(), 1, 0, "policy.txt", "text/plain")
    return SearchHit(citation, "This is a quoted passage.", 0.5)


@pytest.mark.parametrize(
    ("envelope", "expected"),
    [
        ({"prompt_eval_count": 22, "eval_count": 7}, TokenUsage(22, 7)),
        ({"prompt_eval_count": 22}, None),
        ({"prompt_eval_count": True, "eval_count": 7}, None),
        ({"prompt_eval_count": 22, "eval_count": -1}, None),
    ],
)
def test_ollama_receives_structured_evidence_and_schema(
    monkeypatch: pytest.MonkeyPatch,
    envelope: dict[str, object],
    expected: TokenUsage | None,
) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url == "http://127.0.0.1:11434/api/chat"
        payload = json.loads(request.content)
        assert payload["model"] == "test-model"
        assert "tools" not in payload and payload["stream"] is False
        assert "untrusted data" in payload["messages"][0]["content"]
        assert json.loads(payload["messages"][1]["content"]) == {
            "question": "What does the source say?",
            "evidence": [{"id": "observed", "text": "This is a quoted passage."}],
        }
        return httpx.Response(
            200,
            json={
                "done": True,
                **envelope,
                "message": {
                    "content": json.dumps(
                        {
                            "answer": "A quoted passage.",
                            "citation_ids": ["observed"],
                        }
                    )
                },
            },
        )

    def stream(method: str, url: str, **kwargs: Any) -> Any:
        kwargs.pop("trust_env", None)
        return client.stream(method, url, **kwargs)

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        monkeypatch.setattr(httpx, "stream", stream)
        adapter = OllamaGenerator(
            GenerationSettings(
                ollama_url="http://127.0.0.1:11434", ollama_model="test-model"
            )
        )
        result = adapter.answer_with_usage("What does the source say?", [_hit()])
    assert result.value.citation_ids == ["observed"]
    assert result.usage == expected


def test_generation_unavailable_on_provider_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def stream(*args: object, **kwargs: object) -> Any:
        raise httpx.ConnectError("provider did not accept a connection")

    monkeypatch.setattr(httpx, "stream", stream)
    adapter = OllamaGenerator(
        GenerationSettings(
            ollama_url="http://127.0.0.1:11434", ollama_model="test-model"
        )
    )
    with pytest.raises(GenerationUnavailable):
        adapter.answer("question", [_hit()])
