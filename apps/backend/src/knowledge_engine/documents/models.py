from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

type ContentType = Literal["text/plain", "application/pdf"]


@dataclass(frozen=True, slots=True)
class Source:
    filename: str
    content_type: ContentType
    data: bytes
    sha256: str


@dataclass(frozen=True, slots=True)
class Document:
    id: UUID
    workspace_id: UUID
    knowledge_base_id: UUID
    filename: str
    content_type: ContentType
    byte_size: int
    state: Literal["queued", "processing", "ready", "failed"]
    current_generation: UUID | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class DocumentPage:
    items: list[Document]
    next_cursor: UUID | None


@dataclass(frozen=True, slots=True)
class IngestionJob:
    id: UUID
    workspace_id: UUID
    knowledge_base_id: UUID
    document_id: UUID
    indexing_version: int
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    attempts: int
    error_code: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class QueuedIngestion:
    document_id: UUID
    job_id: UUID
