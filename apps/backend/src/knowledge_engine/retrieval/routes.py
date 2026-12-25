from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)
from sqlalchemy import Engine

from knowledge_engine.generation.service import (
    GeneratedAnswer,
    GenerationUnavailable,
    Generator,
    generate_answer,
)
from knowledge_engine.identity.principal import Principal, ServicePrincipal
from knowledge_engine.identity.routes import AUTH_RESPONSES, PrincipalAuthenticator
from knowledge_engine.knowledge_bases.models import (
    QueryRewrite,
    RankingMode,
    RetrievalStrategy,
)
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.retrieval.models import (
    MetadataFilters,
    QueryExceedsTokenWindow,
    RetrievalResult,
    RetrievalUnavailable,
    UnsupportedQueryModel,
)
from knowledge_engine.retrieval.providers import QueryEncoder, QueryRewriter, Reranker
from knowledge_engine.retrieval.repository import CandidateSearch
from knowledge_engine.retrieval.service import Retrieval
from knowledge_engine.workspaces.authorization import Permission
from knowledge_engine.workspaces.repository import authorize_service
from knowledge_engine.workspaces.routes import (
    WorkspaceRoute,
    validate_postgres_text,
    workspace_actor,
    workspace_call,
)

type QueryText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=1000),
    AfterValidator(validate_postgres_text),
]


class FiltersInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_ids: Annotated[tuple[UUID, ...], Field(max_length=100)] | None = None
    content_type: Literal["text/plain", "application/pdf"] | None = None
    created_from: AwareDatetime | None = None
    created_before: AwareDatetime | None = None

    @model_validator(mode="after")
    def valid_range(self) -> Self:
        start: datetime | None = self.created_from
        end: datetime | None = self.created_before
        if start is not None and end is not None and start >= end:
            raise ValueError("The creation range must be increasing")
        return self

    def filters(self) -> MetadataFilters:
        return MetadataFilters(
            self.document_ids,
            self.content_type,
            self.created_from,
            self.created_before,
        )


class RetrievalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: QueryText
    filters: FiltersInput = Field(default_factory=FiltersInput)
    top_k: Annotated[int, Field(strict=True, ge=1, le=100)] | None = None
    ranking_mode: RankingMode | None = None
    strategy: RetrievalStrategy | None = None
    query_rewrite: QueryRewrite | None = None


def create_retrieval_router(
    engine: Engine,
    authenticate: PrincipalAuthenticator,
    encoders: Sequence[QueryEncoder],
    reranker: Reranker | None,
    generator: Generator | None,
    rewriter: QueryRewriter | None = None,
) -> APIRouter:
    bases = KnowledgeBases(engine)
    retrieval = Retrieval(bases, CandidateSearch(engine), encoders, reranker, rewriter)
    router = APIRouter(
        prefix="/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}",
        tags=["retrieval"],
        route_class=WorkspaceRoute,
        responses=AUTH_RESPONSES,
    )

    def _retrieve(
        workspace: UUID, kb: UUID, principal: Principal, request: RetrievalRequest
    ) -> RetrievalResult:
        actor = workspace_actor(principal, workspace)
        if isinstance(actor, ServicePrincipal):
            authorize_service(
                engine,
                actor,
                workspace,
                Permission.KNOWLEDGE_BASES_READ,
                Permission.RETRIEVAL_QUERY,
            )
        try:
            return retrieval.retrieve(
                actor,
                workspace,
                kb,
                request.query,
                request.filters.filters(),
                request.top_k,
                request.ranking_mode,
                request.strategy,
                request.query_rewrite,
            )
        except QueryExceedsTokenWindow:
            raise HTTPException(422, "Query exceeds the model token limit") from None
        except UnsupportedQueryModel:
            raise HTTPException(
                422, "The active indexing profile has no query encoder"
            ) from None
        except RetrievalUnavailable as error:
            raise HTTPException(503, str(error)) from None

    @router.post("/retrieve")
    @workspace_call
    def retrieve(
        workspace_id: UUID,
        kb_id: UUID,
        request: RetrievalRequest,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> RetrievalResult:
        return _retrieve(workspace_id, kb_id, principal, request)

    @router.post("/generate", tags=["generation"])
    @workspace_call
    def generate(
        workspace_id: UUID,
        kb_id: UUID,
        request: RetrievalRequest,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> GeneratedAnswer:
        result = _retrieve(workspace_id, kb_id, principal, request)
        try:
            answer = generate_answer(generator, request.query, result)
        except GenerationUnavailable:
            raise HTTPException(503, "Generation provider unavailable") from None
        bases.get(workspace_actor(principal, workspace_id), workspace_id, kb_id)
        return answer

    return router
