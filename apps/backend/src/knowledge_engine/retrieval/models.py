from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from knowledge_engine.knowledge_bases.models import RankingMode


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
    dense_score: float
    rerank_score: float | None = None


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    workspace_id: UUID
    knowledge_base_id: UUID
    ranking_mode: RankingMode
    embedding_model: ModelIdentity
    reranking_model: ModelIdentity | None
    candidate_count: int
    minimum_dense_score: float
    hits: list[SearchHit]


class RetrievalUnavailable(Exception):
    pass


class QueryExceedsTokenWindow(Exception):
    pass


class UnsupportedQueryModel(Exception):
    pass
