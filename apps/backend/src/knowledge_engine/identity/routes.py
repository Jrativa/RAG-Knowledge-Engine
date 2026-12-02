import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.repository import resolve_human
from knowledge_engine.identity.tokens import (
    AccessTokenVerifier,
    InvalidAccessToken,
    JwksCache,
    KeyServiceUnavailable,
)

logger = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False, bearerFormat="JWT")


class HumanProfile(BaseModel):
    id: UUID
    email: str | None
    display_name: str | None


class AuthError(BaseModel):
    detail: str


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Unauthorized",
        headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
    )


def create_identity_router(engine: Engine, settings: AuthSettings) -> APIRouter:
    verifier = None
    if settings.issuer and settings.audience and settings.jwks_url:
        verifier = AccessTokenVerifier(
            settings.issuer,
            settings.audience,
            JwksCache(settings.jwks_url, settings.jwks_ca_file),
        )

    router = APIRouter(prefix="/v1", tags=["identity"])

    @router.get(
        "/me",
        responses={
            401: {
                "model": AuthError,
                "description": "Human authentication required",
                "headers": {"WWW-Authenticate": {"schema": {"type": "string"}}},
            },
            503: {"model": AuthError, "description": "Authentication unavailable"},
        },
    )
    async def me(
        response: Response,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> HumanProfile:
        if credentials is None or verifier is None:
            raise _unauthorized()

        try:
            identity = await verifier.verify(credentials.credentials)
            principal = await run_in_threadpool(
                resolve_human, engine, identity, allow_jit=settings.allow_jit
            )
        except InvalidAccessToken:
            raise _unauthorized() from None
        except (KeyServiceUnavailable, SQLAlchemyError):
            logger.warning("Human authentication backend is unavailable")
            raise HTTPException(
                status_code=503,
                detail="Authentication unavailable",
                headers={"Cache-Control": "no-store"},
            ) from None

        if principal is None:
            raise _unauthorized()
        response.headers["Cache-Control"] = "no-store"
        return HumanProfile(
            id=principal.id, email=principal.email, display_name=principal.display_name
        )

    return router
