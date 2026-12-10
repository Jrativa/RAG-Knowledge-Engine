from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class KnowledgeBase:
    id: UUID
    workspace_id: UUID
    name: str
    description: str | None
    current_indexing_version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class RetrievalConfig:
    top_k: int


@dataclass(frozen=True, slots=True)
class IndexingConfig:
    embedding_model_id: str
    embedding_model_revision: str
    embedding_dimensions: int
    chunk_size: int
    chunk_overlap: int


@dataclass(frozen=True, slots=True)
class IndexingProfile:
    workspace_id: UUID
    knowledge_base_id: UUID
    version: int
    config: IndexingConfig
    created_at: datetime
