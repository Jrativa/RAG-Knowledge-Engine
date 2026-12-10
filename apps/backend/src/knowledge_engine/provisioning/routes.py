import logging
from collections.abc import Callable
from functools import wraps
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from knowledge_engine.identity.routes import AUTH_RESPONSES, unauthorized
from knowledge_engine.provisioning.credentials import (
    ProvisioningCredential,
    verify_provisioning_credential,
)
from knowledge_engine.provisioning.repository import ProvisionedWorkspace, Provisioning
from knowledge_engine.service_accounts.models import IssuedServiceKey
from knowledge_engine.service_accounts.routes import (
    CreateServiceAccount,
    IssueKey,
    KeyPage,
)
from knowledge_engine.workspaces.routes import PageSize, WorkspaceName, WorkspaceRoute

logger = logging.getLogger(__name__)
_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="ProvisioningBearer",
    bearerFormat="Provisioning credential",
)
_NO_STORE = {"Cache-Control": "no-store"}
_ERRORS = {
    "KE403": (403, "Insufficient provisioning permissions"),
    "KE404": (404, "Provisioned workspace or bootstrap key not found"),
    "KE409": (409, "Provisioning request conflicts with current state"),
    "KE422": (422, "Invalid provisioning request"),
}
type ExternalRef = Annotated[str, Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]


class PutProvisionedWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName
    initial_admin_user_id: UUID | None = None
    service_account: CreateServiceAccount


def _unavailable() -> HTTPException:
    logger.warning("Provisioning database operation failed")
    return HTTPException(503, "Provisioning service unavailable", headers=_NO_STORE)


def _audit(
    operation: str,
    outcome: str,
    credential_id: UUID | None = None,
    workspace_id: UUID | None = None,
) -> None:
    event = {"operation": operation, "outcome": outcome}
    if credential_id is not None:
        event["credential_id"] = str(credential_id)
    if workspace_id is not None:
        event["workspace_id"] = str(workspace_id)
    logger.info("Provisioning authorization", extra={"security_event": event})


def _endpoint[**P, T](action: Callable[P, T]) -> Callable[P, T]:
    @wraps(action)
    def execute(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return action(*args, **kwargs)
        except DBAPIError as error:
            state = getattr(error.orig, "sqlstate", None)
            credential = kwargs.get("credential")
            actor = (
                credential.id
                if isinstance(credential, ProvisioningCredential)
                else None
            )
            if state == "KE401":
                _audit(action.__name__, "401", actor)
                raise unauthorized() from None
            mapped = _ERRORS.get(state) if isinstance(state, str) else None
            if mapped is not None:
                _audit(action.__name__, str(mapped[0]), actor)
                raise HTTPException(*mapped, headers=_NO_STORE) from None
            raise _unavailable() from None
        except SQLAlchemyError:
            raise _unavailable() from None

    return execute


def create_provisioning_router(engine: Engine) -> APIRouter:
    repository = Provisioning(engine)
    router = APIRouter(
        prefix="/v1/admin/provisioned-workspaces",
        tags=["workspace provisioning"],
        route_class=WorkspaceRoute,
        responses={
            **AUTH_RESPONSES,
            **{
                code: {"description": description}
                for code, description in _ERRORS.values()
            },
        },
    )

    async def authenticate(
        response: Response,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> ProvisioningCredential:
        if bearer is None:
            _audit("authenticate", "401")
            raise unauthorized()
        try:
            credential = await run_in_threadpool(
                verify_provisioning_credential, engine, bearer.credentials
            )
        except SQLAlchemyError:
            raise _unavailable() from None
        if credential is None:
            _audit("authenticate", "401")
            raise unauthorized()
        response.headers.update(_NO_STORE)
        return credential

    @router.put(
        "/{external_ref}",
        status_code=201,
        responses={200: {"model": ProvisionedWorkspace}},
    )
    @_endpoint
    def put(
        external_ref: ExternalRef,
        request: PutProvisionedWorkspace,
        response: Response,
        credential: Annotated[ProvisioningCredential, Depends(authenticate)],
    ) -> ProvisionedWorkspace:
        result, replayed = repository.put(
            credential,
            external_ref,
            name=request.name,
            initial_admin_user_id=request.initial_admin_user_id,
            account_name=request.service_account.name,
            account_description=request.service_account.description,
            account_scopes=request.service_account.allowed_scopes,
        )
        if replayed:
            response.status_code = 200
        _audit(
            "provision_workspace",
            "200" if replayed else "201",
            credential.id,
            result.workspace_id,
        )
        return result

    @router.post("/{external_ref}/bootstrap-keys", status_code=201)
    @_endpoint
    def issue(
        external_ref: ExternalRef,
        request: IssueKey,
        credential: Annotated[ProvisioningCredential, Depends(authenticate)],
    ) -> IssuedServiceKey:
        result = repository.issue(
            credential, external_ref, request.scopes, request.expires_in_days
        )
        _audit("issue_bootstrap_key", "201", credential.id, result.key.workspace_id)
        return result

    @router.get("/{external_ref}/bootstrap-keys")
    @_endpoint
    def list_keys(
        external_ref: ExternalRef,
        credential: Annotated[ProvisioningCredential, Depends(authenticate)],
        limit: PageSize = 50,
        after: UUID | None = None,
    ) -> KeyPage:
        keys = repository.keys(credential, external_ref, after, limit + 1)
        _audit("list_bootstrap_keys", "200", credential.id)
        return KeyPage(keys[:limit], keys[limit - 1].id if len(keys) > limit else None)

    @router.delete("/{external_ref}/bootstrap-keys/{key_id}", status_code=204)
    @_endpoint
    def revoke(
        external_ref: ExternalRef,
        key_id: UUID,
        credential: Annotated[ProvisioningCredential, Depends(authenticate)],
    ) -> Response:
        repository.revoke(credential, external_ref, key_id)
        _audit("revoke_bootstrap_key", "204", credential.id)
        return Response(status_code=204, headers=_NO_STORE)

    return router
