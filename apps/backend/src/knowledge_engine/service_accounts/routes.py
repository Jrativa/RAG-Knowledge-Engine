from dataclasses import dataclass
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Engine

from knowledge_engine.identity.principal import Principal
from knowledge_engine.identity.routes import (
    AUTH_RESPONSES,
    AuthError,
    PrincipalAuthenticator,
)
from knowledge_engine.service_accounts.models import (
    IssuedServiceKey,
    ServiceAccount,
    ServiceAccountStatus,
    ServiceKey,
    ServiceScope,
)
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workspaces.routes import (
    PageSize,
    WorkspaceName,
    WorkspaceRoute,
    human_actor_id,
    validate_postgres_text,
    workspace_call,
)


def _distinct_scopes(scopes: list[ServiceScope]) -> list[ServiceScope]:
    if len(set(scopes)) != len(scopes):
        raise ValueError("Scopes must be distinct")
    return scopes


type AllowedScopes = Annotated[
    list[ServiceScope], Field(max_length=2), AfterValidator(_distinct_scopes)
]
type KeyScopes = Annotated[
    list[ServiceScope],
    Field(min_length=1, max_length=2),
    AfterValidator(_distinct_scopes),
]
type Description = Annotated[
    str, Field(max_length=1000), AfterValidator(validate_postgres_text)
]


class CreateServiceAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName
    description: Description | None = None
    allowed_scopes: AllowedScopes


class UpdateServiceAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName | None = None
    description: Description | None = None
    status: ServiceAccountStatus | None = None
    allowed_scopes: AllowedScopes | None = None

    @model_validator(mode="after")
    def require_edit(self) -> Self:
        if not self.model_fields_set or any(
            getattr(self, name) is None
            for name in self.model_fields_set
            if name != "description"
        ):
            raise ValueError("Supply a valid service account update")
        return self


class IssueKey(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scopes: KeyScopes
    expires_in_days: Annotated[int, Field(strict=True, ge=1, le=90)] = 30


@dataclass(frozen=True, slots=True)
class ServiceAccountPage:
    items: list[ServiceAccount]
    next_cursor: UUID | None


@dataclass(frozen=True, slots=True)
class KeyPage:
    items: list[ServiceKey]
    next_cursor: UUID | None


def create_service_account_router(
    engine: Engine, authenticate: PrincipalAuthenticator
) -> APIRouter:
    repository = ServiceAccounts(engine)
    router = APIRouter(
        prefix="/v1/workspaces/{workspace_id}/service-accounts",
        tags=["service accounts"],
        route_class=WorkspaceRoute,
        responses={
            **AUTH_RESPONSES,
            403: {
                "model": AuthError,
                "description": "Insufficient workspace permissions",
            },
            404: {
                "model": AuthError,
                "description": "Workspace, account, or key not found",
            },
            503: {"model": AuthError, "description": "Backend unavailable"},
        },
    )

    @router.post("", status_code=201)
    @workspace_call
    def create_account(
        workspace_id: UUID,
        request: CreateServiceAccount,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> ServiceAccount:
        return repository.create(
            human_actor_id(principal, workspace_id),
            workspace_id,
            request.name,
            request.description,
            request.allowed_scopes,
        )

    @router.get("")
    @workspace_call
    def list_accounts(
        workspace_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
        limit: PageSize = 50,
        after: UUID | None = None,
    ) -> ServiceAccountPage:
        results = repository.list_accounts(
            human_actor_id(principal, workspace_id), workspace_id, after, limit + 1
        )
        return ServiceAccountPage(
            results[:limit], results[limit - 1].id if len(results) > limit else None
        )

    @router.get("/{service_account_id}")
    @workspace_call
    def get_account(
        workspace_id: UUID,
        service_account_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> ServiceAccount:
        return repository.get(
            human_actor_id(principal, workspace_id), workspace_id, service_account_id
        )

    @router.patch("/{service_account_id}")
    @workspace_call
    def update_account(
        workspace_id: UUID,
        service_account_id: UUID,
        request: UpdateServiceAccount,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> ServiceAccount:
        return repository.update(
            human_actor_id(principal, workspace_id),
            workspace_id,
            service_account_id,
            name=request.name,
            description=request.description,
            set_description="description" in request.model_fields_set,
            status=request.status,
            allowed_scopes=request.allowed_scopes,
        )

    @router.post(
        "/{service_account_id}/api-keys",
        status_code=201,
        responses={
            409: {"model": AuthError, "description": "Service account suspended"}
        },
        description="Issue a key and return its bearer secret once.",
    )
    @workspace_call
    def issue_key(
        workspace_id: UUID,
        service_account_id: UUID,
        request: IssueKey,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> IssuedServiceKey:
        return repository.issue(
            human_actor_id(principal, workspace_id),
            workspace_id,
            service_account_id,
            request.scopes,
            request.expires_in_days,
        )

    @router.get("/{service_account_id}/api-keys")
    @workspace_call
    def list_keys(
        workspace_id: UUID,
        service_account_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
        limit: PageSize = 50,
        after: UUID | None = None,
    ) -> KeyPage:
        results = repository.list_keys(
            human_actor_id(principal, workspace_id),
            workspace_id,
            service_account_id,
            after,
            limit + 1,
        )
        return KeyPage(
            results[:limit], results[limit - 1].id if len(results) > limit else None
        )

    @router.delete("/{service_account_id}/api-keys/{key_id}", status_code=204)
    @workspace_call
    def revoke_key(
        workspace_id: UUID,
        service_account_id: UUID,
        key_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Response:
        repository.revoke(
            human_actor_id(principal, workspace_id),
            workspace_id,
            service_account_id,
            key_id,
        )
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    return router
