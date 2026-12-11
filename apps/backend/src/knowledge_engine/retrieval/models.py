from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from knowledge_engine.knowledge_bases.models import (
    QueryRewrite,
    RankingMode,
    RetrievalStrategy,
)


@dataclass(frozen=True, slots=True)
class ModelIdentity:
    id: str
    revision: str
    dimensions: int | None = None


@dataclass(frozen=True, slots=True)
class MetadataFilters:
    document_ids: tuple[UUID, ...] | None = None
    content_type: Literal["application/pdf", "text/plain"] | None = None
    created_from: datetime | None = None
    created_before: datetime | None = None


@dataclass(frozen=True, slots=True)
class Citation:
    id: str
    document_id: UUID
    generation_id: UUID
    indexing_version: int
    ordinal: int
    filename: str
    content_type: str


@dataclass(frozen=True, slots=True)
class SearchHit:
    citation: Citation
    content: str
    dense_score: float | None
    rerank_score: float | None = None
    lexical_score: float | None = None
    dense_rank: int | None = None
    lexical_rank: int | None = None
    fusion_score: float | None = None


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    workspace_id: UUID
    knowledge_base_id: UUID
    ranking_mode: RankingMode
    embedding_model: ModelIdentity | None
    reranking_model: ModelIdentity | None
    candidate_count: int
    minimum_dense_score: float | None
    hits: list[SearchHit]
    strategy: RetrievalStrategy = "dense"
    query_rewrite: QueryRewrite = "none"
    rewrite_model: str | None = None


class RetrievalUnavailable(Exception):
    pass


class QueryExceedsTokenWindow(Exception):
    pass


class UnsupportedQueryModel(Exception):
    pass
