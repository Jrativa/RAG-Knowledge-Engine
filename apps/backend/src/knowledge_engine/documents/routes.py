import hashlib
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy import Engine
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.types import Message

from knowledge_engine.documents.models import (
    ContentType,
    Document,
    DocumentPage,
    IngestionJob,
    QueuedIngestion,
    Source,
)
from knowledge_engine.documents.processing import EmbeddingCatalog
from knowledge_engine.documents.repository import Documents, UnsupportedIndexingProfile
from knowledge_engine.documents.storage import (
    MAX_SOURCE_BYTES,
    SourceStorage,
    StorageError,
)
from knowledge_engine.identity.principal import Principal
from knowledge_engine.identity.routes import AUTH_RESPONSES, PrincipalAuthenticator
from knowledge_engine.workspaces.repository import WorkspaceActor
from knowledge_engine.workspaces.routes import (
    PageSize,
    WorkspaceRoute,
    validate_postgres_text,
    workspace_actor,
    workspace_call,
)

type IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=200, pattern=r"^[!-~]+$"),
]


async def _read_source(request: Request) -> Source:
    if (
        request.headers.get("content-type", "").split(";", 1)[0].lower()
        != "multipart/form-data"
    ):
        raise HTTPException(415, "Expected a multipart file")
    received = 0

    async def receive() -> Message:
        nonlocal received
        message = await request.receive()
        received += len(message.get("body", b""))
        if received > MAX_SOURCE_BYTES + 16_384:
            raise HTTPException(413, "Upload exceeds the size limit")
        return message

    limited = Request(request.scope, receive=receive)
    async with limited.form(max_files=1, max_fields=0) as form:
        file = form.get("file")
        if not isinstance(file, UploadFile) or file.filename is None:
            raise HTTPException(422, "Expected one file")
        filename = file.filename
        if (
            not filename
            or len(filename) > 255
            or any(ord(c) < 32 or c in "/\\\x7f" for c in filename)
        ):
            raise HTTPException(422, "Invalid filename")
        try:
            validate_postgres_text(filename)
        except ValueError:
            raise HTTPException(422, "Invalid filename") from None
        data = await file.read(MAX_SOURCE_BYTES + 1)
        if len(data) > MAX_SOURCE_BYTES:
            raise HTTPException(413, "Upload exceeds the size limit")
        if not data:
            raise HTTPException(422, "Empty source")
        content_type: ContentType
        if filename.lower().endswith(".pdf") and data.startswith(b"%PDF-"):
            content_type = "application/pdf"
        elif filename.lower().endswith(".txt") and not data.startswith(b"%PDF-"):
            content_type = "text/plain"
        else:
            raise HTTPException(415, "Expected a PDF or TXT source")
        return Source(filename, content_type, data, hashlib.sha256(data).hexdigest())


def create_document_router(
    engine: Engine,
    authenticate: PrincipalAuthenticator,
    storage: SourceStorage | None,
    embeddings: EmbeddingCatalog,
) -> APIRouter:
    documents = Documents(engine, embeddings)
    router = APIRouter(
        prefix="/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}",
        route_class=WorkspaceRoute,
        tags=["documents"],
        responses=AUTH_RESPONSES,
    )

    @workspace_call
    def authorize(principal: Principal, workspace: UUID, kb: UUID) -> WorkspaceActor:
        actor = workspace_actor(principal, workspace)
        documents.authorize_upload(actor, workspace, kb)
        return actor

    @workspace_call
    def persist(
        actor: WorkspaceActor, workspace: UUID, kb: UUID, key: str, source: Source
    ) -> QueuedIngestion:
        if storage is None:
            raise HTTPException(503, "Ingestion storage unavailable")
        try:
            return documents.upload(actor, workspace, kb, key, source, storage)
        except StorageError:
            raise HTTPException(503, "Ingestion storage unavailable") from None
        except UnsupportedIndexingProfile:
            raise HTTPException(422, "Indexing profile is not executable") from None

    @router.post(
        "/documents",
        status_code=202,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["file"],
                            "properties": {
                                "file": {"type": "string", "format": "binary"}
                            },
                        }
                    }
                },
            }
        },
    )
    async def upload(
        workspace_id: UUID,
        kb_id: UUID,
        request: Request,
        principal: Annotated[Principal, Depends(authenticate)],
        idempotency_key: IdempotencyKey,
    ) -> QueuedIngestion:
        actor = await run_in_threadpool(authorize, principal, workspace_id, kb_id)
        source = await _read_source(request)
        return await run_in_threadpool(
            persist, actor, workspace_id, kb_id, idempotency_key, source
        )

    @router.get("/documents")
    @workspace_call
    def list_documents(
        workspace_id: UUID,
        kb_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
        limit: PageSize = 50,
        after: UUID | None = None,
    ) -> DocumentPage:
        rows = documents.list(
            workspace_actor(principal, workspace_id),
            workspace_id,
            kb_id,
            after,
            limit + 1,
        )
        return DocumentPage(
            rows[:limit], rows[limit - 1].id if len(rows) > limit else None
        )

    @router.get("/documents/{document_id}")
    @workspace_call
    def get(
        workspace_id: UUID,
        kb_id: UUID,
        document_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Document:
        return documents.get(
            workspace_actor(principal, workspace_id), workspace_id, kb_id, document_id
        )

    @router.get("/jobs/{job_id}")
    @workspace_call
    def job(
        workspace_id: UUID,
        kb_id: UUID,
        job_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> IngestionJob:
        return documents.job(
            workspace_actor(principal, workspace_id), workspace_id, kb_id, job_id
        )

    @router.post("/documents/{document_id}/reindex", status_code=202)
    @workspace_call
    def reindex(
        workspace_id: UUID,
        kb_id: UUID,
        document_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
        idempotency_key: IdempotencyKey,
    ) -> QueuedIngestion:
        try:
            return documents.reindex(
                workspace_actor(principal, workspace_id),
                workspace_id,
                kb_id,
                document_id,
                idempotency_key,
            )
        except UnsupportedIndexingProfile:
            raise HTTPException(422, "Indexing profile is not executable") from None

    @router.delete("/documents/{document_id}", status_code=204)
    @workspace_call
    def delete(
        workspace_id: UUID,
        kb_id: UUID,
        document_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Response:
        documents.delete(
            workspace_actor(principal, workspace_id), workspace_id, kb_id, document_id
        )
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    return router
