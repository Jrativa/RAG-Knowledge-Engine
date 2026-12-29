"""Response and request shapes, mirroring docs/api/openapi.json.

Values keep their JSON form: IDs are strings and timestamps are ISO 8601
strings. A test checks every shape here against the committed contract.
"""

from typing import Any, Literal, NotRequired, TypedDict, final

ServiceScope = Literal[
    "workspace:read",
    "members:read",
    "knowledge_bases:read",
    "knowledge_bases:write",
    "retrieval:query",
    "documents:read",
    "documents:write",
    "evaluations:read",
    "evaluations:write",
]
RankingMode = Literal["dense", "reranked"]
RetrievalStrategy = Literal["dense", "lexical", "hybrid"]
QueryRewrite = Literal["none", "ollama"]
ChunkUnit = Literal["tokens", "characters"]
ContentType = Literal["text/plain", "application/pdf"]
JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
RunStatus = Literal["queued", "running", "succeeded", "failed"]
RunError = Literal[
    "invalid_evaluation",
    "corpus_changed",
    "access_revoked",
    "time_limit",
    "evaluation_failed",
    "attempts_exhausted",
]


# Final, so that a check such as `"workspace_id" in profile` narrows the union.
@final
class HumanProfile(TypedDict):
    id: str
    email: str | None
    display_name: str | None


@final
class ServiceProfile(TypedDict):
    type: NotRequired[Literal["service_account"]]
    id: str
    workspace_id: str
    scopes: list[ServiceScope]


class Workspace(TypedDict):
    id: str
    name: str
    type: Literal["personal", "organization"]
    status: Literal["active", "archived"]
    owner_user_id: str | None
    owner_integration_id: NotRequired[str | None]
    created_at: str
    updated_at: str


class IndexingSettings(TypedDict):
    embedding_model_id: str
    embedding_model_revision: str
    embedding_dimensions: int
    chunk_size: int
    chunk_overlap: int
    chunk_unit: NotRequired[ChunkUnit]


class RetrievalSettings(TypedDict):
    top_k: int
    ranking_mode: NotRequired[RankingMode | None]
    strategy: NotRequired[RetrievalStrategy | None]
    query_rewrite: NotRequired[QueryRewrite | None]


class KnowledgeBase(TypedDict):
    id: str
    workspace_id: str
    name: str
    description: str | None
    current_indexing_version: int
    created_at: str
    updated_at: str


class KnowledgeBasePage(TypedDict):
    items: list[KnowledgeBase]
    next_cursor: str | None


class QueuedIngestion(TypedDict):
    document_id: str
    job_id: str


class Document(TypedDict):
    id: str
    workspace_id: str
    knowledge_base_id: str
    filename: str
    content_type: ContentType
    byte_size: int
    state: Literal["queued", "processing", "ready", "failed"]
    current_generation: str | None
    created_at: str
    updated_at: str


class DocumentPage(TypedDict):
    items: list[Document]
    next_cursor: str | None


class IngestionJob(TypedDict):
    id: str
    workspace_id: str
    knowledge_base_id: str
    document_id: str
    indexing_version: int
    status: JobStatus
    attempts: int
    error_code: str | None
    created_at: str
    updated_at: str


class MetadataFilters(TypedDict, total=False):
    document_ids: list[str] | None
    content_type: ContentType | None
    created_from: str | None
    created_before: str | None


class ModelIdentity(TypedDict):
    id: str
    revision: str
    dimensions: NotRequired[int | None]


class Citation(TypedDict):
    id: str
    document_id: str
    generation_id: str
    indexing_version: int
    ordinal: int
    filename: str
    content_type: str


class SearchHit(TypedDict):
    citation: Citation
    content: str
    dense_score: float | None
    rerank_score: NotRequired[float | None]
    lexical_score: NotRequired[float | None]
    dense_rank: NotRequired[int | None]
    lexical_rank: NotRequired[int | None]
    fusion_score: NotRequired[float | None]


class RetrievalResult(TypedDict):
    workspace_id: str
    knowledge_base_id: str
    ranking_mode: RankingMode
    embedding_model: ModelIdentity | None
    reranking_model: ModelIdentity | None
    candidate_count: int
    minimum_dense_score: float | None
    hits: list[SearchHit]
    strategy: NotRequired[RetrievalStrategy]
    query_rewrite: NotRequired[QueryRewrite]
    rewrite_model: NotRequired[str | None]


class GeneratedAnswer(TypedDict):
    answer: str | None
    abstained: bool
    citations: list[Citation]
    generation_model: str | None
    retrieval: RetrievalResult
    evidence_limit: NotRequired[int]


class Report(TypedDict):
    id: str
    dataset_id: str
    dataset_version: int
    created_at: str
    report: dict[str, Any]


class EvaluationRun(TypedDict):
    id: str
    dataset_id: str
    dataset_version: int
    configurations: list[dict[str, Any]]
    status: RunStatus
    attempts: int
    error_code: RunError | None
    report_id: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None


class CreateServiceAccount(TypedDict):
    name: str
    description: NotRequired[str | None]
    allowed_scopes: list[ServiceScope]


class ProvisionedWorkspace(TypedDict):
    external_ref: str
    workspace_id: str
    service_account_id: str


class ServiceKey(TypedDict):
    id: str
    workspace_id: str
    service_account_id: str
    created_by: str | None
    created_by_integration_id: NotRequired[str | None]
    scopes: list[ServiceScope]
    created_at: str
    expires_at: str
    revoked_at: str | None


class IssuedServiceKey(TypedDict):
    key: ServiceKey
    api_key: str
