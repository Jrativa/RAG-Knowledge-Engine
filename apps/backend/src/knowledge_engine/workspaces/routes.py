import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from functools import wraps
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from knowledge_engine.identity.principal import HumanPrincipal
from knowledge_engine.identity.routes import (
    AUTH_RESPONSES,
    AuthError,
    HumanAuthenticator,
)
from knowledge_engine.workspaces.models import (
    MemberRole,
    Membership,
    Workspace,
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceNotFound,
    WorkspaceType,
)
from knowledge_engine.workspaces.repository import Workspaces

logger = logging.getLogger(__name__)
type WorkspaceName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
type PageSize = Annotated[int, Query(ge=1, le=100)]


class RenameWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName

    @field_validator("name")
    @classmethod
    def validate_name_encoding(cls, value: str) -> str:
        if "\0" in value:
            raise ValueError("Name must contain valid PostgreSQL text")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Name must contain valid PostgreSQL text") from None
        return value


class CreateWorkspace(RenameWorkspace):
    type: WorkspaceType


class ChangeMemberRole(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: MemberRole


class TransferOwnership(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UUID


class AddMember(ChangeMemberRole, TransferOwnership):
    pass


@dataclass(frozen=True, slots=True)
class WorkspacePage:
    items: list[Workspace]
    next_cursor: UUID | None


@dataclass(frozen=True, slots=True)
class MembershipPage:
    items: list[Membership]
    next_cursor: UUID | None


class WorkspaceRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        route = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await route(request)
            except RequestValidationError as error:
                details = [
                    {
                        "loc": [
                            part.encode("utf-8", "replace").decode("utf-8")
                            if isinstance(part, str)
                            else part
                            for part in problem["loc"]
                        ],
                        "msg": problem["msg"],
                        "type": problem["type"],
                    }
                    for problem in error.errors()
                ]
                return JSONResponse(
                    {"detail": details},
                    status_code=422,
                    headers={"Cache-Control": "no-store"},
                )

        return handle


def _workspace_call[**P, T](action: Callable[P, T]) -> Callable[P, T]:
    @wraps(action)
    def execute(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return action(*args, **kwargs)
        except WorkspaceNotFound as error:
            raise HTTPException(
                404, str(error), headers={"Cache-Control": "no-store"}
            ) from None
        except WorkspaceForbidden as error:
            raise HTTPException(
                403, str(error), headers={"Cache-Control": "no-store"}
            ) from None
        except WorkspaceConflict as error:
            raise HTTPException(
                409, str(error), headers={"Cache-Control": "no-store"}
            ) from None
        except SQLAlchemyError:
            logger.warning("Workspace database operation failed")
            raise HTTPException(
                503,
                "Workspace service unavailable",
                headers={"Cache-Control": "no-store"},
            ) from None

    return execute


def create_workspace_router(
    engine: Engine, authenticate: HumanAuthenticator
) -> APIRouter:
    repository = Workspaces(engine)
    router = APIRouter(
        prefix="/v1/workspaces",
        tags=["workspaces"],
        route_class=WorkspaceRoute,
        responses={
            **AUTH_RESPONSES,
            503: {"model": AuthError, "description": "Backend unavailable"},
        },
    )
    scoped: dict[int | str, dict[str, object]] = {
        404: {"model": AuthError, "description": "Workspace or member not found"}
    }
    mutation: dict[int | str, dict[str, object]] = {
        **scoped,
        403: {"model": AuthError, "description": "Insufficient workspace permissions"},
        409: {"model": AuthError, "description": "Workspace conflict"},
    }

    @router.post(
        "",
        status_code=201,
        responses={
            403: {"model": AuthError, "description": "Workspace creation forbidden"}
        },
    )
    @_workspace_call
    def create_workspace(
        request: CreateWorkspace,
        principal: Annotated[HumanPrincipal, Depends(authenticate)],
    ) -> Workspace:
        return repository.create(principal.id, request.name, request.type)

    @router.get("")
    @_workspace_call
    def list_workspaces(
        principal: Annotated[HumanPrincipal, Depends(authenticate)],
        limit: PageSize = 50,
        after: UUID | None = None,
    ) -> WorkspacePage:
        results = repository.list_own(principal.id, after, limit + 1)
        return WorkspacePage(
            results[:limit], results[limit - 1].id if len(results) > limit else None
        )

    @router.get("/{workspace_id}", responses=scoped)
    @_workspace_call
    def get_workspace(
        workspace_id: UUID, principal: Annotated[HumanPrincipal, Depends(authenticate)]
    ) -> Workspace:
        return repository.get(principal.id, workspace_id)

    @router.patch("/{workspace_id}", responses=mutation)
    @_workspace_call
    def rename_workspace(
        workspace_id: UUID,
        request: RenameWorkspace,
        principal: Annotated[HumanPrincipal, Depends(authenticate)],
    ) -> Workspace:
        return repository.rename(principal.id, workspace_id, request.name)

    @router.get("/{workspace_id}/members", responses=scoped)
    @_workspace_call
    def list_members(
        workspace_id: UUID,
        principal: Annotated[HumanPrincipal, Depends(authenticate)],
        limit: PageSize = 50,
        after: UUID | None = None,
    ) -> MembershipPage:
        results = repository.list_members(principal.id, workspace_id, after, limit + 1)
        return MembershipPage(
            results[:limit],
            results[limit - 1].user_id if len(results) > limit else None,
        )

    @router.post("/{workspace_id}/members", status_code=201, responses=mutation)
    @_workspace_call
    def add_member(
        workspace_id: UUID,
        request: AddMember,
        principal: Annotated[HumanPrincipal, Depends(authenticate)],
    ) -> Membership:
        return repository.add_member(
            principal.id, workspace_id, request.user_id, request.role
        )

    @router.patch("/{workspace_id}/members/{user_id}", responses=mutation)
    @_workspace_call
    def change_member_role(
        workspace_id: UUID,
        user_id: UUID,
        request: ChangeMemberRole,
        principal: Annotated[HumanPrincipal, Depends(authenticate)],
    ) -> Membership:
        return repository.change_role(principal.id, workspace_id, user_id, request.role)

    @router.delete(
        "/{workspace_id}/members/{user_id}", status_code=204, responses=mutation
    )
    @_workspace_call
    def remove_member(
        workspace_id: UUID,
        user_id: UUID,
        principal: Annotated[HumanPrincipal, Depends(authenticate)],
    ) -> Response:
        repository.remove_member(principal.id, workspace_id, user_id)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @router.post("/{workspace_id}/transfer-ownership", responses=mutation)
    @_workspace_call
    def transfer_ownership(
        workspace_id: UUID,
        request: TransferOwnership,
        principal: Annotated[HumanPrincipal, Depends(authenticate)],
    ) -> Workspace:
        return repository.transfer(principal.id, workspace_id, request.user_id)

    return router
