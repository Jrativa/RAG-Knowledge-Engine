from dataclasses import dataclass
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)
from sqlalchemy import Engine

from knowledge_engine.identity.principal import Principal
from knowledge_engine.identity.routes import (
    AUTH_RESPONSES,
    AuthError,
    PrincipalAuthenticator,
)
from knowledge_engine.knowledge_bases.models import (
    ChunkUnit,
    IndexingConfig,
    IndexingProfile,
    KnowledgeBase,
    QueryRewrite,
    RankingMode,
    RetrievalConfig,
    RetrievalStrategy,
)
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.workspaces.routes import (
    PageSize,
    WorkspaceName,
    WorkspaceRoute,
    human_actor_id,
    validate_postgres_text,
    workspace_actor,
    workspace_call,
)

_MAX_VERSION = 2_147_483_647
type ModelIdentifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=255),
    AfterValidator(validate_postgres_text),
]
type Description = Annotated[
    str, Field(max_length=1000), AfterValidator(validate_postgres_text)
]


class IndexingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    embedding_model_id: ModelIdentifier
    embedding_model_revision: ModelIdentifier
    embedding_dimensions: Annotated[int, Field(strict=True, ge=1, le=65536)]
    chunk_size: Annotated[int, Field(strict=True, ge=1, le=8192)]
    chunk_overlap: Annotated[int, Field(strict=True, ge=0, le=8191)]
    chunk_unit: ChunkUnit = "tokens"

    @model_validator(mode="after")
    def validate_overlap(self) -> Self:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("Chunk overlap must be smaller than chunk size")
        return self

    def config(self) -> IndexingConfig:
        return IndexingConfig(
            self.embedding_model_id,
            self.embedding_model_revision,
            self.embedding_dimensions,
            self.chunk_size,
            self.chunk_overlap,
            self.chunk_unit,
        )


class PublishIndexingSettings(IndexingSettings):
    expected_version: Annotated[int, Field(strict=True, ge=1, le=_MAX_VERSION)]


class RetrievalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    top_k: Annotated[int, Field(strict=True, ge=1, le=100)]
    ranking_mode: RankingMode | None = None
    strategy: RetrievalStrategy | None = None
    query_rewrite: QueryRewrite | None = None


class CreateKnowledgeBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName
    description: Description | None = None
    indexing_config: IndexingSettings
    retrieval_config: RetrievalSettings = Field(
        default_factory=lambda: RetrievalSettings(top_k=10)
    )


class PatchKnowledgeBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName | None = None
    description: Description | None = None

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set or (
            "name" in self.model_fields_set and self.name is None
        ):
            raise ValueError("Supply a name or description update")
        return self


@dataclass(frozen=True, slots=True)
class KnowledgeBasePage:
    items: list[KnowledgeBase]
    next_cursor: UUID | None


@dataclass(frozen=True, slots=True)
class IndexingProfilePage:
    items: list[IndexingProfile]
    next_cursor: int | None


def create_knowledge_base_router(
    engine: Engine, authenticate: PrincipalAuthenticator
) -> APIRouter:
    repository = KnowledgeBases(engine)
    router = APIRouter(
        prefix="/v1/workspaces/{workspace_id}/knowledge-bases",
        tags=["knowledge bases"],
        route_class=WorkspaceRoute,
        responses={
            **AUTH_RESPONSES,
            403: {
                "model": AuthError,
                "description": "Insufficient workspace permissions",
            },
            404: {"model": AuthError, "description": "Resource not found"},
        },
    )

    @router.post("", status_code=201)
    @workspace_call
    def create(
        workspace_id: UUID,
        request: CreateKnowledgeBase,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> KnowledgeBase:
        return repository.create(
            workspace_actor(principal, workspace_id),
            workspace_id,
            request.name,
            request.description,
            request.indexing_config.config(),
            RetrievalConfig(
                request.retrieval_config.top_k,
                request.retrieval_config.ranking_mode or "dense",
                request.retrieval_config.strategy or "dense",
                request.retrieval_config.query_rewrite or "none",
            ),
        )

    @router.get("")
    @workspace_call
    def list_workspace(
        workspace_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
        limit: PageSize = 50,
        after: UUID | None = None,
    ) -> KnowledgeBasePage:
        records = repository.list_own(
            workspace_actor(principal, workspace_id),
            workspace_id,
            after,
            limit + 1,
        )
        return KnowledgeBasePage(
            records[:limit],
            records[limit - 1].id if len(records) > limit else None,
        )

    @router.get("/{kb_id}")
    @workspace_call
    def get(
        workspace_id: UUID,
        kb_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> KnowledgeBase:
        return repository.get(
            workspace_actor(principal, workspace_id), workspace_id, kb_id
        )

    @router.patch("/{kb_id}")
    @workspace_call
    def update(
        workspace_id: UUID,
        kb_id: UUID,
        request: PatchKnowledgeBase,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> KnowledgeBase:
        return repository.update(
            workspace_actor(principal, workspace_id),
            workspace_id,
            kb_id,
            name=request.name,
            description=request.description,
            set_description="description" in request.model_fields_set,
        )

    @router.delete("/{kb_id}", status_code=204)
    @workspace_call
    def delete(
        workspace_id: UUID,
        kb_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Response:
        repository.delete(human_actor_id(principal, workspace_id), workspace_id, kb_id)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @router.get("/{kb_id}/retrieval-config")
    @workspace_call
    def retrieval(
        workspace_id: UUID,
        kb_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> RetrievalConfig:
        return repository.retrieval(
            workspace_actor(principal, workspace_id), workspace_id, kb_id
        )

    @router.put("/{kb_id}/retrieval-config")
    @workspace_call
    def replace_retrieval(
        workspace_id: UUID,
        kb_id: UUID,
        request: RetrievalSettings,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> RetrievalConfig:
        return repository.replace_retrieval(
            workspace_actor(principal, workspace_id),
            workspace_id,
            kb_id,
            request.top_k,
            request.ranking_mode,
            request.strategy,
            request.query_rewrite,
        )

    @router.get("/{kb_id}/indexing-config")
    @workspace_call
    def indexing(
        workspace_id: UUID,
        kb_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> IndexingProfile:
        return repository.profile(
            workspace_actor(principal, workspace_id), workspace_id, kb_id
        )

    @router.put(
        "/{kb_id}/indexing-config",
        responses={
            409: {
                "model": AuthError,
                "description": "Expected indexing version is stale",
            }
        },
    )
    @workspace_call
    def publish_index_config(
        workspace_id: UUID,
        kb_id: UUID,
        request: PublishIndexingSettings,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> IndexingProfile:
        return repository.publish(
            workspace_actor(principal, workspace_id),
            workspace_id,
            kb_id,
            request.expected_version,
            request.config(),
        )

    @router.get("/{kb_id}/indexing-profiles")
    @workspace_call
    def indexing_history(
        workspace_id: UUID,
        kb_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
        limit: PageSize = 50,
        after: Annotated[int, Query(ge=0, le=_MAX_VERSION)] = 0,
    ) -> IndexingProfilePage:
        records = repository.profiles(
            workspace_actor(principal, workspace_id),
            workspace_id,
            kb_id,
            after,
            limit + 1,
        )
        return IndexingProfilePage(
            records[:limit],
            records[limit - 1].version if len(records) > limit else None,
        )

    @router.get("/{kb_id}/indexing-profiles/{version}")
    @workspace_call
    def indexing_profile(
        workspace_id: UUID,
        kb_id: UUID,
        version: Annotated[int, Path(ge=1, le=_MAX_VERSION)],
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> IndexingProfile:
        return repository.profile(
            workspace_actor(principal, workspace_id),
            workspace_id,
            kb_id,
            version,
        )

    return router
