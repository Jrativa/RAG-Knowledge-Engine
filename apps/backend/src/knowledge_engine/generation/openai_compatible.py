import httpx

from knowledge_engine.core.openai_compatible import (
    OpenAICompatibleSettings,
    OpenAICompatibleUnavailable,
    openai_chat,
)
from knowledge_engine.core.usage import ProviderResult
from knowledge_engine.generation.prompt import MAX_ANSWER_TOKENS, answer_messages
from knowledge_engine.generation.service import GenerationUnavailable, ModelAnswer
from knowledge_engine.retrieval.models import SearchHit


class OpenAICompatibleGenerator:
    def __init__(self, settings: OpenAICompatibleSettings) -> None:
        self.settings = settings
        self.model = settings.openai_model

    def answer(self, query: str, evidence: list[SearchHit]) -> ModelAnswer:
        return self.answer_with_usage(query, evidence).value

    def answer_with_usage(
        self, query: str, evidence: list[SearchHit]
    ) -> ProviderResult[ModelAnswer]:
        try:
            content = openai_chat(
                self.settings,
                answer_messages(query, evidence),
                "grounded_answer",
                ModelAnswer.model_json_schema(),
                MAX_ANSWER_TOKENS,
            )
        except (httpx.HTTPError, OpenAICompatibleUnavailable):
            raise GenerationUnavailable from None
        # An invalid answer body raises ValidationError, which callers turn
        # into an abstention, as with the Ollama adapter.
        return ProviderResult(
            ModelAnswer.model_validate_json(content.value), content.usage
        )
