from dataclasses import replace
from math import isfinite
from uuid import UUID

from knowledge_engine.knowledge_bases.models import RankingMode
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.retrieval.models import (
    MetadataFilters,
    QueryExceedsTokenWindow,
    RetrievalResult,
    RetrievalUnavailable,
    SearchHit,
    UnsupportedQueryModel,
)
from knowledge_engine.retrieval.providers import QueryEncoder, Reranker
from knowledge_engine.retrieval.repository import DenseSearch

MINIMUM_DENSE_SCORE = 0.2


class Retrieval:
    def __init__(
        self,
        bases: KnowledgeBases,
        search: DenseSearch,
        encoder: QueryEncoder,
        reranker: Reranker | None,
    ) -> None:
        self.bases = bases
        self.search = search
        self.encoder = encoder
        self.reranker = reranker

    def retrieve(
        self,
        actor: UUID,
        workspace: UUID,
        kb: UUID,
        query: str,
        filters: MetadataFilters,
        top_k: int | None,
        mode: RankingMode | None,
    ) -> RetrievalResult:
        settings = self.bases.retrieval(actor, workspace, kb)
        profile = self.bases.profile(actor, workspace, kb).config
        model = self.encoder.identity
        if (
            profile.embedding_model_id,
            profile.embedding_model_revision,
            profile.embedding_dimensions,
        ) != (model.id, model.revision, model.dimensions):
            raise UnsupportedQueryModel
        ranking = mode or settings.ranking_mode
        reranker = self.reranker if ranking == "reranked" else None
        if ranking == "reranked" and reranker is None:
            raise RetrievalUnavailable("Reranker unavailable")
        try:
            vector = [float(value) for value in self.encoder.encode(query)]
            if (
                len(vector) != model.dimensions
                or not all(isfinite(value) and abs(value) <= 3.4e38 for value in vector)
                or not any(abs(value) >= 1e-38 for value in vector)
            ):
                raise ValueError("Invalid query embedding")
        except QueryExceedsTokenWindow:
            raise
        except Exception:
            raise RetrievalUnavailable("Query encoder unavailable") from None
        limit = top_k or settings.top_k
        candidates = self.search.search(
            actor,
            workspace,
            kb,
            model,
            vector,
            filters,
            min(100, 4 * limit) if reranker is not None else limit,
        )
        eligible = [hit for hit in candidates if hit.dense_score >= MINIMUM_DENSE_SCORE]
        results = (
            _rerank(reranker, query, eligible) if reranker is not None else eligible
        )
        return RetrievalResult(
            workspace,
            kb,
            ranking,
            model,
            reranker.identity if reranker is not None else None,
            len(candidates),
            MINIMUM_DENSE_SCORE,
            results[:limit],
        )


def _rerank(reranker: Reranker, query: str, hits: list[SearchHit]) -> list[SearchHit]:
    if not hits:
        return []
    try:
        scores = [
            float(value)
            for value in reranker.score(query, [hit.content for hit in hits])
        ]
        if len(scores) != len(hits) or not all(map(isfinite, scores)):
            raise ValueError("Invalid scores")
    except QueryExceedsTokenWindow:
        raise
    except Exception:
        raise RetrievalUnavailable("Reranker unavailable") from None
    ranked = sorted(
        zip(scores, hits, strict=True), key=lambda pair: pair[0], reverse=True
    )
    return [replace(hit, rerank_score=score) for score, hit in ranked]
