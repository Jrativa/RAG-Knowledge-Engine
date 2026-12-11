import json
from typing import Any

import httpx
import pytest

from knowledge_engine.retrieval.models import RetrievalUnavailable
from knowledge_engine.retrieval.rewrite import OllamaQueryRewriter, RewriteSettings
from knowledge_engine.retrieval.service import _rewrite


@pytest.mark.parametrize(
    ("content", "status"),
    [
        ('{"query":"rotate API key"}', 200),
        ('{"query":"   "}', 200),
        ('{"query":"bad\\u0000query"}', 200),
        ('{"query":"ok","extra":"unexpected"}', 200),
        ("not JSON", 200),
        ("{}", 503),
    ],
)
def test_ollama_rewrite_sends_only_question_and_validates_response(
    monkeypatch: pytest.MonkeyPatch, content: str, status: int
) -> None:
    question = "How do I rotate my API key?"
    calls = 0

    def reply(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url == "http://127.0.0.1:11434/api/chat"
        payload = json.loads(request.content)
        assert payload["model"] == "rewrite-model"
        assert "tools" not in payload and payload["stream"] is False
        assert payload["format"]["required"] == ["query"]
        assert json.loads(payload["messages"][1]["content"]) == {"question": question}
        return httpx.Response(
            status, json={"done": True, "message": {"content": content}}
        )

    def stream(method: str, url: str, **kwargs: Any) -> Any:
        assert kwargs.pop("trust_env") is False
        return client.stream(method, url, **kwargs)

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        monkeypatch.setattr(httpx, "stream", stream)
        rewriter = OllamaQueryRewriter(
            RewriteSettings(
                ollama_url="http://127.0.0.1:11434", ollama_model="rewrite-model"
            )
        )
        if content == '{"query":"rotate API key"}':
            assert _rewrite(rewriter, question) == "rotate API key"
        else:
            with pytest.raises(
                RetrievalUnavailable, match="Query rewriter unavailable"
            ):
                _rewrite(rewriter, question)
    assert calls == 1
