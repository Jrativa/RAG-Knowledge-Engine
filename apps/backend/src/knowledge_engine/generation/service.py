from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from knowledge_engine.core.metrics import stage
from knowledge_engine.core.usage import ProviderResult, TokenUsage
from knowledge_engine.retrieval.models import Citation, RetrievalResult, SearchHit

MAX_EVIDENCE_CHUNKS = 8
MAX_EVIDENCE_CHARACTERS = 12_000


class ModelAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    answer: str | None = Field(max_length=4000)
    citation_ids: list[str] = Field(max_length=MAX_EVIDENCE_CHUNKS)


class Generator(Protocol):
    @property
    def model(self) -> str: ...

    def answer(self, query: str, evidence: list[SearchHit]) -> ModelAnswer: ...


@runtime_checkable
class MeteredGenerator(Protocol):
    def answer_with_usage(
        self, query: str, evidence: list[SearchHit]
    ) -> ProviderResult[ModelAnswer]: ...


@dataclass(frozen=True, slots=True)
class GeneratedAnswer:
    answer: str | None
    abstained: bool
    citations: list[Citation]
    generation_model: str | None
    retrieval: RetrievalResult
    evidence_limit: int = MAX_EVIDENCE_CHUNKS


class GenerationUnavailable(Exception):
    pass


def _bounded_evidence(hits: list[SearchHit]) -> list[SearchHit]:
    evidence: list[SearchHit] = []
    remaining = MAX_EVIDENCE_CHARACTERS
    for hit in hits[:MAX_EVIDENCE_CHUNKS]:
        if len(hit.content) > remaining:
            break
        evidence.append(hit)
        remaining -= len(hit.content)
    return evidence


def generate_answer(
    generator: Generator | None,
    query: str,
    retrieval: RetrievalResult,
    *,
    record_usage: Callable[[TokenUsage | None], None] | None = None,
) -> GeneratedAnswer:
    evidence = _bounded_evidence(retrieval.hits)
    if not evidence:
        return GeneratedAnswer(None, True, [], None, retrieval)
    if generator is None:
        raise GenerationUnavailable
    try:
        with stage("generation"):
            if record_usage is not None and isinstance(generator, MeteredGenerator):
                response = generator.answer_with_usage(query, evidence)
                record_usage(response.usage)
                answer = response.value
            else:
                answer = generator.answer(query, evidence)
                if record_usage is not None:
                    record_usage(None)
    except ValidationError:
        return GeneratedAnswer(None, True, [], generator.model, retrieval)
    except Exception:
        raise GenerationUnavailable from None

    allowed = {hit.citation.id: hit.citation for hit in evidence}
    ids = dict.fromkeys(answer.citation_ids)
    if (
        answer.answer is None
        or not answer.answer.strip()
        or not ids
        or any(citation_id not in allowed for citation_id in ids)
    ):
        return GeneratedAnswer(None, True, [], generator.model, retrieval)
    return GeneratedAnswer(
        answer.answer.strip(),
        False,
        [allowed[citation_id] for citation_id in ids],
        generator.model,
        retrieval,
    )
