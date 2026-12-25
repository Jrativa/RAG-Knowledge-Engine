from typing import Literal

from pydantic_settings import SettingsConfigDict

from knowledge_engine.core.ollama import OllamaSettings
from knowledge_engine.core.openai_compatible import OpenAICompatibleSettings
from knowledge_engine.generation.ollama import OllamaGenerator
from knowledge_engine.generation.openai_compatible import OpenAICompatibleGenerator
from knowledge_engine.generation.service import Generator


class GenerationSettings(OllamaSettings, OpenAICompatibleSettings):
    model_config = SettingsConfigDict(
        env_prefix="KE_GENERATION_", hide_input_in_errors=True
    )

    provider: Literal["ollama", "openai_compatible"] = "ollama"


def create_generator(settings: GenerationSettings) -> Generator | None:
    """Return the configured generator, or None when generation is disabled."""
    if settings.provider == "openai_compatible":
        return OpenAICompatibleGenerator(settings) if settings.configured else None
    if settings.ollama_url and settings.ollama_model:
        return OllamaGenerator(settings)
    return None
