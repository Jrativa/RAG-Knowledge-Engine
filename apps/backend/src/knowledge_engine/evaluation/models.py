from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from knowledge_engine.knowledge_bases.models import (
    QueryRewrite,
    RankingMode,
    RetrievalStrategy,
)
from knowledge_engine.workspaces.routes import validate_postgres_text

type Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120),
    AfterValidator(validate_postgres_text),
]
type QueryText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=1000),
    AfterValidator(validate_postgres_text),
]
type Reference = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=4000),
    AfterValidator(validate_postgres_text),
]
type Version = Annotated[int, Field(strict=True, ge=1, le=2147483647)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class EvaluationCase(Input):
    id: Name
    query: QueryText
    relevance: dict[UUID, Annotated[int, Field(strict=True, ge=0, le=3)]] = Field(
        default_factory=dict, max_length=100
    )
    reference_answer: Reference | None = None
    expected_abstention: Annotated[bool, Field(strict=True)] | None = None


class DatasetContent(Input):
    document_ids: Annotated[list[UUID], Field(min_length=1, max_length=100)]
    # Runs above the synchronous limit must use evaluation runs.
    cases: Annotated[list[EvaluationCase], Field(min_length=1, max_length=50)]

    @model_validator(mode="after")
    def validate_dataset(self) -> Self:
        documents = set(self.document_ids)
        if len(documents) != len(self.document_ids):
            raise ValueError("Corpus document IDs must be unique")
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Case IDs must be unique")
        if any(not documents.issuperset(case.relevance) for case in self.cases):
            raise ValueError("Judgments must reference corpus documents")
        if any(
            case.expected_abstention and case.reference_answer for case in self.cases
        ):
            raise ValueError("An abstention case cannot have a reference answer")
        return self


class CreateDataset(DatasetContent):
    name: Name


class PublishVersion(DatasetContent):
    expected_version: Version


class CorpusDocument(BaseModel):
    document_id: UUID
    generation_id: UUID
    indexing_version: int


class Dataset(BaseModel):
    id: UUID
    name: str
    latest_version: int
    created_at: datetime


class DatasetVersion(BaseModel):
    dataset_id: UUID
    version: int
    digest: str
    corpus: list[CorpusDocument]
    cases: list[EvaluationCase]
    created_at: datetime


class RetrievalConfig(Input):
    name: Name
    kind: Literal["retrieval", "generation"]
    strategy: RetrievalStrategy = "dense"
    ranking_mode: RankingMode = "dense"
    query_rewrite: QueryRewrite = "none"
    top_k: Annotated[int, Field(strict=True, ge=1, le=100)] = 10


class LongContextConfig(Input):
    name: Name
    kind: Literal["long_context"]


type Experiment = Annotated[
    RetrievalConfig | LongContextConfig, Field(discriminator="kind")
]


class RunRequest(Input):
    dataset_id: UUID
    dataset_version: Version
    configurations: Annotated[list[Experiment], Field(min_length=1, max_length=4)]

    @model_validator(mode="after")
    def unique_configurations(self) -> Self:
        if len({item.name for item in self.configurations}) != len(self.configurations):
            raise ValueError("Configuration names must be unique")
        return self


class ReportSummary(BaseModel):
    id: UUID
    dataset_id: UUID
    dataset_version: int
    created_at: datetime


class Report(ReportSummary):
    report: dict[str, object]


type RunStatus = Literal["queued", "running", "succeeded", "failed"]
type RunError = Literal[
    "invalid_evaluation",
    "corpus_changed",
    "access_revoked",
    "time_limit",
    "evaluation_failed",
    "attempts_exhausted",
]


# Response copies of the experiment inputs. Reusing the input models in a
# response would rename their schemas in the committed contract.
class RunRetrievalConfig(BaseModel):
    name: str
    kind: Literal["retrieval", "generation"]
    strategy: RetrievalStrategy
    ranking_mode: RankingMode
    query_rewrite: QueryRewrite
    top_k: int


class RunLongContextConfig(BaseModel):
    name: str
    kind: Literal["long_context"]


type RunConfiguration = Annotated[
    RunRetrievalConfig | RunLongContextConfig, Field(discriminator="kind")
]


class EvaluationRun(BaseModel):
    """An evaluation queued for a worker. report_id is set once it succeeds."""

    id: UUID
    dataset_id: UUID
    dataset_version: int
    configurations: list[RunConfiguration]
    status: RunStatus
    attempts: int
    error_code: RunError | None
    report_id: UUID | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
