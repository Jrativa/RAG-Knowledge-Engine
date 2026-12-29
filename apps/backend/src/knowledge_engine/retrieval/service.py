from collections.abc import Callable, Sequence
from dataclasses import replace
from math import isfinite
from typing import Protocol, runtime_checkable
from uuid import UUID

from knowledge_engine.core.metrics import stage
from knowledge_engine.core.usage import ProviderResult, TokenUsage
from knowledge_engine.knowledge_bases.models import (
    IndexingConfig,
    QueryRewrite,
    RankingMode,
    RetrievalStrategy,
)
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.retrieval.models import (
    MetadataFilters,
    ModelIdentity,
    QueryExceedsTokenWindow,
    RetrievalResult,
    RetrievalUnavailable,
    SearchHit,
    UnsupportedQueryModel,
)
from knowledge_engine.retrieval.providers import QueryEncoder, QueryRewriter, Reranker
from knowledge_engine.retrieval.repository import CandidateSearch
from knowledge_engine.workspaces.repository import WorkspaceActor

MINIMUM_DENSE_SCORE = 0.2
_RRF_K = 60


@runtime_checkable
class MeteredRewriter(Protocol):
    def rewrite_with_usage(self, query: str) -> ProviderResult[str]: ...


class Retrieval:
    def __init__(
        self,
        bases: KnowledgeBases,
        search: CandidateSearch,
        encoders: Sequence[QueryEncoder],
        reranker: Reranker | None,
        rewriter: QueryRewriter | None = None,
    ) -> None:
        self.bases = bases
        self.search = search
        self.encoders = tuple(encoders)
        self.reranker = reranker
        self.rewriter = rewriter

    def retrieve(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb: UUID,
        query: str,
        filters: MetadataFilters,
        top_k: int | None,
        mode: RankingMode | None,
        strategy: RetrievalStrategy | None = None,
        query_rewrite: QueryRewrite | None = None,
        *,
        record_rewrite_usage: Callable[[TokenUsage | None], None] | None = None,
    ) -> RetrievalResult:
        settings = self.bases.retrieval(actor, workspace, kb)
        ranking = mode or settings.ranking_mode
        strategy = strategy or settings.strategy
        query_rewrite = query_rewrite or settings.query_rewrite
        encoder: QueryEncoder | None = None
        if strategy != "lexical":
            encoder = self.encoder_for(self.bases.profile(actor, workspace, kb).config)
            if encoder is None:
                raise UnsupportedQueryModel
        model = encoder.identity if encoder is not None else None
        reranker = self.reranker if ranking == "reranked" else None
        if ranking == "reranked" and reranker is None:
            raise RetrievalUnavailable("Reranker unavailable")
        rewriter = self.rewriter if query_rewrite == "ollama" else None
        if query_rewrite == "ollama" and rewriter is None:
            raise RetrievalUnavailable("Query rewriter unavailable")
        search_query = query
        if rewriter is not None:
            with stage("rewrite"):
                search_query = _rewrite(rewriter, query, record_rewrite_usage)
        limit = top_k or settings.top_k
        candidate_limit = (
            min(100, 4 * limit)
            if reranker is not None or strategy == "hybrid"
            else limit
        )
        dense = None
        if encoder is not None and model is not None:
            with stage("encode"):
                dense = (model, self._encode(encoder, search_query, model))
        with stage(f"search_{strategy}"):
            candidates = self.search.search(
                actor,
                workspace,
                kb,
                filters,
                candidate_limit,
                dense=dense,
                lexical=search_query if strategy != "dense" else None,
            )
        dense_hits = [
            replace(hit, dense_rank=rank)
            for rank, hit in enumerate(
                (
                    hit
                    for hit in candidates
                    if hit.dense_score is not None
                    and hit.dense_score >= MINIMUM_DENSE_SCORE
                ),
                1,
            )
        ]
        lexical_hits = [
            replace(hit, lexical_rank=rank)
            for rank, hit in enumerate(
                (hit for hit in candidates if hit.lexical_score is not None), 1
            )
        ]
        if strategy == "hybrid":
            eligible = _fuse(dense_hits, lexical_hits)[:candidate_limit]
            candidate_count = len(eligible)
        else:
            eligible = dense_hits if strategy == "dense" else lexical_hits
            candidate_count = len(candidates)
        results = eligible
        if reranker is not None:
            with stage("rerank"):
                results = _rerank(reranker, query, eligible)
        return RetrievalResult(
            workspace,
            kb,
            ranking,
            model,
            reranker.identity if reranker is not None else None,
            candidate_count,
            MINIMUM_DENSE_SCORE if model is not None else None,
            results[:limit],
            strategy,
            query_rewrite,
            rewriter.model if rewriter is not None else None,
        )

    def encoder_for(self, config: IndexingConfig) -> QueryEncoder | None:
        """Return the encoder whose exact identity matches the indexing profile."""
        identity = ModelIdentity(
            config.embedding_model_id,
            config.embedding_model_revision,
            config.embedding_dimensions,
        )
        return next((e for e in self.encoders if e.identity == identity), None)

    @staticmethod
    def _encode(encoder: QueryEncoder, query: str, model: ModelIdentity) -> list[float]:
        try:
            vector = [float(value) for value in encoder.encode(query)]
            if (
                len(vector) != model.dimensions
                or not all(isfinite(value) and abs(value) <= 3.4e38 for value in vector)
                or not any(abs(value) >= 1e-38 for value in vector)
            ):
                raise ValueError("Invalid query embedding")
            return vector
        except QueryExceedsTokenWindow:
            raise
        except Exception:
            raise RetrievalUnavailable("Query encoder unavailable") from None


def _rewrite(
    rewriter: QueryRewriter,
    query: str,
    record_usage: Callable[[TokenUsage | None], None] | None = None,
) -> str:
    try:
        if record_usage is not None and isinstance(rewriter, MeteredRewriter):
            response = rewriter.rewrite_with_usage(query)
            record_usage(response.usage)
            rewritten = response.value.strip()
        else:
            rewritten = rewriter.rewrite(query).strip()
            if record_usage is not None:
                record_usage(None)
        if not 1 <= len(rewritten) <= 1000 or "\x00" in rewritten:
            raise ValueError("Invalid rewritten query")
        rewritten.encode("utf-8")
        return rewritten
    except Exception:
        raise RetrievalUnavailable("Query rewriter unavailable") from None


def _fuse(
    dense_hits: list[SearchHit], lexical_hits: list[SearchHit]
) -> list[SearchHit]:
    hits = {hit.citation.id: hit for hit in dense_hits}
    for lexical in lexical_hits:
        dense = hits.get(lexical.citation.id)
        hits[lexical.citation.id] = replace(
            lexical,
            dense_score=dense.dense_score if dense is not None else None,
            dense_rank=dense.dense_rank if dense is not None else None,
        )

    def order(hit: SearchHit) -> tuple[float, int, UUID, UUID, int]:
        ranks = [
            rank for rank in (hit.dense_rank, hit.lexical_rank) if rank is not None
        ]
        citation = hit.citation
        return (
            -sum(1 / (_RRF_K + rank) for rank in ranks),
            min(ranks),
            citation.document_id,
            citation.generation_id,
            citation.ordinal,
        )

    return [
        replace(hit, fusion_score=-order(hit)[0])
        for hit in sorted(hits.values(), key=order)
    ]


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
