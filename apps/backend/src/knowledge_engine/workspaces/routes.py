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
from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from knowledge_engine.identity.principal import Principal, ServicePrincipal
from knowledge_engine.identity.routes import (
    AUTH_RESPONSES,
    AuthError,
    PrincipalAuthenticator,
    unauthorized,
)
from knowledge_engine.service_accounts.models import InvalidServiceCredential
from knowledge_engine.workspaces.models import (
    MemberRole,
    Membership,
    Workspace,
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceNotFound,
    WorkspaceType,
)
from knowledge_engine.workspaces.repository import WorkspaceActor, Workspaces

logger = logging.getLogger(__name__)


def validate_postgres_text(value: str) -> str:
    if "\0" in value:
        raise ValueError("Value must contain valid PostgreSQL text")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Value must contain valid PostgreSQL text") from None
    return value


type WorkspaceName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120),
    AfterValidator(validate_postgres_text),
]
type PageSize = Annotated[int, Query(ge=1, le=100)]


class RenameWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName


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
                            for part in (
                                problem["loc"][:-1]
                                if problem["type"] == "extra_forbidden"
                                else problem["loc"]
                            )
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


def workspace_call[**P, T](action: Callable[P, T]) -> Callable[P, T]:
    @wraps(action)
    def execute(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return action(*args, **kwargs)
        except InvalidServiceCredential:
            raise unauthorized() from None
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


def human_actor_id(principal: Principal, workspace_id: UUID | None = None) -> UUID:
    if isinstance(principal, ServicePrincipal):
        if workspace_id is not None and principal.workspace_id != workspace_id:
            raise WorkspaceNotFound("Workspace not found")
        raise WorkspaceForbidden("Insufficient workspace permissions")
    return principal.id


def workspace_actor(principal: Principal, workspace_id: UUID) -> WorkspaceActor:
    """Return the actor for a route that also accepts scoped service keys."""
    if isinstance(principal, ServicePrincipal):
        if principal.workspace_id != workspace_id:
            raise WorkspaceNotFound("Workspace not found")
        return principal
    return principal.id


def create_workspace_router(
    engine: Engine, authenticate: PrincipalAuthenticator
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
    forbidden = {
        "model": AuthError,
        "description": "Insufficient workspace permissions",
    }
    scoped: dict[int | str, dict[str, object]] = {
        403: forbidden,
        404: {"model": AuthError, "description": "Workspace or member not found"},
    }
    mutation: dict[int | str, dict[str, object]] = {
        **scoped,
        409: {"model": AuthError, "description": "Workspace conflict"},
    }

    @router.post(
        "",
        status_code=201,
        responses={
            403: {"model": AuthError, "description": "Workspace creation forbidden"}
        },
    )
    @workspace_call
    def create_workspace(
        request: CreateWorkspace,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Workspace:
        return repository.create(human_actor_id(principal), request.name, request.type)

    @router.get("", responses={403: forbidden})
    @workspace_call
    def list_workspaces(
        principal: Annotated[Principal, Depends(authenticate)],
        limit: PageSize = 50,
        after: UUID | None = None,
    ) -> WorkspacePage:
        actor = principal if isinstance(principal, ServicePrincipal) else principal.id
        results = repository.list_own(actor, after, limit + 1)
        return WorkspacePage(
            results[:limit], results[limit - 1].id if len(results) > limit else None
        )

    @router.get("/{workspace_id}", responses=scoped)
    @workspace_call
    def get_workspace(
        workspace_id: UUID, principal: Annotated[Principal, Depends(authenticate)]
    ) -> Workspace:
        actor = principal if isinstance(principal, ServicePrincipal) else principal.id
        return repository.get(actor, workspace_id)

    @router.patch("/{workspace_id}", responses=mutation)
    @workspace_call
    def rename_workspace(
        workspace_id: UUID,
        request: RenameWorkspace,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Workspace:
        return repository.rename(
            human_actor_id(principal, workspace_id), workspace_id, request.name
        )

    @router.get("/{workspace_id}/members", responses=scoped)
    @workspace_call
    def list_members(
        workspace_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
        limit: PageSize = 50,
        after: UUID | None = None,
    ) -> MembershipPage:
        actor = principal if isinstance(principal, ServicePrincipal) else principal.id
        results = repository.list_members(actor, workspace_id, after, limit + 1)
        return MembershipPage(
            results[:limit],
            results[limit - 1].user_id if len(results) > limit else None,
        )

    @router.post("/{workspace_id}/members", status_code=201, responses=mutation)
    @workspace_call
    def add_member(
        workspace_id: UUID,
        request: AddMember,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Membership:
        return repository.add_member(
            human_actor_id(principal, workspace_id),
            workspace_id,
            request.user_id,
            request.role,
        )

    @router.patch("/{workspace_id}/members/{user_id}", responses=mutation)
    @workspace_call
    def change_member_role(
        workspace_id: UUID,
        user_id: UUID,
        request: ChangeMemberRole,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Membership:
        return repository.change_role(
            human_actor_id(principal, workspace_id), workspace_id, user_id, request.role
        )

    @router.delete(
        "/{workspace_id}/members/{user_id}", status_code=204, responses=mutation
    )
    @workspace_call
    def remove_member(
        workspace_id: UUID,
        user_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Response:
        repository.remove_member(
            human_actor_id(principal, workspace_id), workspace_id, user_id
        )
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @router.post("/{workspace_id}/transfer-ownership", responses=mutation)
    @workspace_call
    def transfer_ownership(
        workspace_id: UUID,
        request: TransferOwnership,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Workspace:
        return repository.transfer(
            human_actor_id(principal, workspace_id), workspace_id, request.user_id
        )

    return router
