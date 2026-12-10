import logging
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.principal import (
    Principal,
    ServicePrincipal,
)
from knowledge_engine.identity.repository import resolve_human
from knowledge_engine.identity.tokens import (
    AccessTokenVerifier,
    InvalidAccessToken,
    JwksCache,
    KeyServiceUnavailable,
)
from knowledge_engine.provisioning.credentials import (
    RESERVED_PREFIX as PROVISIONING_PREFIX,
)
from knowledge_engine.service_accounts.credentials import (
    RESERVED_PREFIX,
    resolve_service,
)
from knowledge_engine.service_accounts.models import (
    InvalidServiceCredential,
    ServiceScope,
)
from knowledge_engine.service_accounts.repository import ServiceAccounts

logger = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False, bearerFormat="JWT or API key")


class HumanProfile(BaseModel):
    id: UUID
    email: str | None
    display_name: str | None


class ServiceProfile(BaseModel):
    type: Literal["service_account"] = "service_account"
    id: UUID
    workspace_id: UUID
    scopes: tuple[ServiceScope, ...]


class AuthError(BaseModel):
    detail: str


def unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Unauthorized",
        headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
    )


def _service_auth_unavailable() -> HTTPException:
    logger.warning("Service authentication backend is unavailable")
    return HTTPException(
        status_code=503,
        detail="Authentication unavailable",
        headers={"Cache-Control": "no-store"},
    )


type PrincipalAuthenticator = Callable[
    [Response, HTTPAuthorizationCredentials | None], Awaitable[Principal]
]

AUTH_RESPONSES: dict[int | str, dict[str, object]] = {
    401: {
        "model": AuthError,
        "description": "Authentication required",
        "headers": {"WWW-Authenticate": {"schema": {"type": "string"}}},
    },
    503: {"model": AuthError, "description": "Authentication unavailable"},
}


def create_principal_authenticator(
    engine: Engine, settings: AuthSettings
) -> PrincipalAuthenticator:
    verifier = None
    if settings.issuer and settings.audience and settings.jwks_url:
        verifier = AccessTokenVerifier(
            settings.issuer,
            settings.audience,
            JwksCache(settings.jwks_url, settings.jwks_ca_file),
        )

    async def authenticate(
        response: Response,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> Principal:
        if credentials is None:
            raise unauthorized()
        raw_credential = credentials.credentials
        if raw_credential.startswith(PROVISIONING_PREFIX):
            raise unauthorized()
        if raw_credential.startswith(RESERVED_PREFIX):
            try:
                service = await run_in_threadpool(
                    resolve_service, engine, raw_credential
                )
            except SQLAlchemyError:
                raise _service_auth_unavailable() from None
            if service is None:
                raise unauthorized()
            response.headers["Cache-Control"] = "no-store"
            return service
        if verifier is None:
            raise unauthorized()

        try:
            identity = await verifier.verify(raw_credential)
            principal = await run_in_threadpool(
                resolve_human, engine, identity, allow_jit=settings.allow_jit
            )
        except InvalidAccessToken:
            raise unauthorized() from None
        except (KeyServiceUnavailable, SQLAlchemyError):
            logger.warning("Human authentication backend is unavailable")
            raise HTTPException(
                status_code=503,
                detail="Authentication unavailable",
                headers={"Cache-Control": "no-store"},
            ) from None

        if principal is None:
            raise unauthorized()
        response.headers["Cache-Control"] = "no-store"
        return principal

    return authenticate


def create_identity_router(
    engine: Engine, authenticate: PrincipalAuthenticator
) -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["identity"])
    services = ServiceAccounts(engine)

    @router.get("/me", responses=AUTH_RESPONSES)
    def me(
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> HumanProfile | ServiceProfile:
        if isinstance(principal, ServicePrincipal):
            try:
                scopes = services.live_scopes(principal)
            except InvalidServiceCredential:
                raise unauthorized() from None
            except SQLAlchemyError:
                raise _service_auth_unavailable() from None
            return ServiceProfile(
                id=principal.id,
                workspace_id=principal.workspace_id,
                scopes=scopes,
            )
        return HumanProfile(
            id=principal.id, email=principal.email, display_name=principal.display_name
        )

    return router
