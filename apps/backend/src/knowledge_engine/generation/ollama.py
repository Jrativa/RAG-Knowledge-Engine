import httpx

from knowledge_engine.core.ollama import OllamaSettings, OllamaUnavailable, ollama_chat
from knowledge_engine.core.usage import ProviderResult
from knowledge_engine.generation.prompt import MAX_ANSWER_TOKENS, answer_messages
from knowledge_engine.generation.service import GenerationUnavailable, ModelAnswer
from knowledge_engine.retrieval.models import SearchHit


class OllamaGenerator:
    def __init__(self, settings: OllamaSettings) -> None:
        self.url = f"{settings.ollama_url}/api/chat"
        self.model = settings.ollama_model

    def answer(self, query: str, evidence: list[SearchHit]) -> ModelAnswer:
        return self.answer_with_usage(query, evidence).value

    def answer_with_usage(
        self, query: str, evidence: list[SearchHit]
    ) -> ProviderResult[ModelAnswer]:
        payload: dict[str, object] = {
            "model": self.model,
            "stream": False,
            "format": ModelAnswer.model_json_schema(),
            "options": {
                "temperature": 0,
                "num_predict": MAX_ANSWER_TOKENS,
                "num_ctx": 8192,
            },
            "messages": answer_messages(query, evidence),
        }
        try:
            content = ollama_chat(self.url, payload)
        except (httpx.HTTPError, OllamaUnavailable):
            raise GenerationUnavailable from None
        return ProviderResult(
            ModelAnswer.model_validate_json(content.value), content.usage
        )
