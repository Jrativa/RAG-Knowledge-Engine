from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, Row, text
from sqlalchemy.exc import DBAPIError

from knowledge_engine.documents.models import (
    Document,
    IngestionJob,
    QueuedIngestion,
    Source,
)
from knowledge_engine.documents.processing import EmbeddingCatalog
from knowledge_engine.documents.storage import SourceStorage, source_key
from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.knowledge_bases.models import IndexingConfig
from knowledge_engine.workspaces.authorization import Permission
from knowledge_engine.workspaces.models import (
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceNotFound,
)
from knowledge_engine.workspaces.repository import (
    WorkspaceActor,
    require_service_scope,
    require_workspace_action,
    workspace_transaction,
)

_DOCUMENT_COLUMNS = (
    "id, workspace_id, knowledge_base_id, filename, content_type, byte_size, state, "
    "current_generation, created_at, updated_at"
)
_JOB_COLUMNS = (
    "id, workspace_id, knowledge_base_id, document_id, indexing_version, status, "
    "attempts, error_code, created_at, updated_at"
)
_SCOPE = "WHERE workspace_id = :workspace AND knowledge_base_id = :kb"


class UnsupportedIndexingProfile(Exception):
    pass


def _document(row: Row[Any] | None) -> Document:
    if row is None:
        raise WorkspaceNotFound("Document not found")
    return Document(**row._mapping)


def _operation(connection: Connection, statement: str, params: dict[str, Any]) -> Any:
    try:
        return connection.scalar(text(statement), params)
    except DBAPIError as error:
        state = getattr(error.orig, "sqlstate", None)
        if state == "KE403":
            raise WorkspaceForbidden("Insufficient workspace permissions") from None
        if state == "KE404":
            raise WorkspaceNotFound("Document or knowledge base not found") from None
        if state == "KE409":
            raise WorkspaceConflict(
                "Duplicate or conflicting ingestion request"
            ) from None
        raise


def _executable_version(
    connection: Connection, workspace: UUID, kb: UUID, catalog: EmbeddingCatalog
) -> int:
    profile = connection.execute(
        text(
            "SELECT p.version, p.embedding_model_id, p.embedding_model_revision, "
            "p.embedding_dimensions, p.chunk_size, p.chunk_overlap, p.chunk_unit "
            "FROM knowledge_engine.knowledge_base_indexing_profiles p "
            "JOIN knowledge_engine.knowledge_bases b "
            "ON b.workspace_id = p.workspace_id AND b.id = p.knowledge_base_id "
            "WHERE p.workspace_id = :workspace AND p.knowledge_base_id = :kb "
            "AND p.version = b.current_indexing_version"
        ),
        {"workspace": workspace, "kb": kb},
    ).one_or_none()
    if profile is None:
        raise WorkspaceNotFound("Knowledge base or indexing profile not found")
    if not catalog.executable(IndexingConfig(*profile[1:])):
        raise UnsupportedIndexingProfile
    return cast(int, profile.version)


def _require_service_access(
    connection: Connection, actor: ServicePrincipal, workspace: UUID, *, write: bool
) -> None:
    if actor.workspace_id != workspace:
        raise WorkspaceNotFound("Workspace not found")
    required = [Permission.KNOWLEDGE_BASES_READ, Permission.DOCUMENTS_READ]
    if write:
        required.append(Permission.DOCUMENTS_WRITE)
    for scope in required:
        require_service_scope(connection, workspace, scope)


class Documents:
    def __init__(self, engine: Engine, embeddings: EmbeddingCatalog) -> None:
        self.engine = engine
        self.embeddings = embeddings

    @contextmanager
    def _scope(
        self, actor: WorkspaceActor, workspace: UUID, kb: UUID, *, write: bool = False
    ) -> Iterator[Connection]:
        with workspace_transaction(self.engine, actor, workspace) as connection:
            if isinstance(actor, ServicePrincipal):
                _require_service_access(connection, actor, workspace, write=write)
            else:
                require_workspace_action(
                    connection, workspace, Permission.KNOWLEDGE_BASES_READ, write=False
                )
            exists = connection.scalar(
                text(
                    "SELECT id FROM knowledge_engine.knowledge_bases "
                    "WHERE workspace_id = :workspace AND id = :kb"
                ),
                {"workspace": workspace, "kb": kb},
            )
            if exists is None:
                raise WorkspaceNotFound("Knowledge base not found")
            if write and not isinstance(actor, ServicePrincipal):
                # Service writes are authorized and serialized by the SQL functions.
                require_workspace_action(
                    connection, workspace, Permission.KNOWLEDGE_BASES_UPDATE, write=True
                )
            yield connection

    def authorize_upload(
        self, actor: WorkspaceActor, workspace: UUID, kb: UUID
    ) -> None:
        with self._scope(actor, workspace, kb, write=True):
            pass

    def upload(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb: UUID,
        request_key: str,
        source: Source,
        storage: SourceStorage,
    ) -> QueuedIngestion:
        params = {
            "workspace": workspace,
            "kb": kb,
            "request_key": request_key,
            "filename": source.filename,
            "media": source.content_type,
            "sha256": source.sha256,
        }
        replay_sql = (
            "SELECT knowledge_engine.ingestion_upload_replay("
            ":workspace, :kb, :request_key, :sha256, :filename, :media)"
        )
        with self._scope(actor, workspace, kb, write=True) as connection:
            reserved = _operation(connection, replay_sql, params)
            if reserved is None:
                version = _executable_version(
                    connection, workspace, kb, self.embeddings
                )
                reserved = _operation(
                    connection,
                    "SELECT knowledge_engine.ingestion_reserve("
                    ":workspace, :kb, :document, :filename, :media, :sha256, "
                    ":size, :version, :request_key)",
                    {
                        **params,
                        "document": uuid4(),
                        "size": len(source.data),
                        "version": version,
                    },
                )
        document_id = UUID(reserved["document_id"])
        if reserved["job_id"] is not None:
            return QueuedIngestion(document_id, UUID(reserved["job_id"]))

        with self._scope(actor, workspace, kb, write=True) as connection:
            # Reconciliation skips this reservation while the S3 write runs.
            reserved = _operation(connection, replay_sql, params)
            if reserved is None or UUID(reserved["document_id"]) != document_id:
                raise WorkspaceConflict("Upload reservation expired")
            if reserved["job_id"] is not None:
                return QueuedIngestion(document_id, UUID(reserved["job_id"]))
            storage.put(
                source_key(workspace, kb, document_id), source.data, source.content_type
            )
            job = _operation(
                connection,
                "SELECT knowledge_engine.ingestion_queue("
                ":workspace, :kb, :document, :version, "
                "CAST(NULL AS text))",
                {**params, "document": document_id, "version": reserved["version"]},
            )
        return QueuedIngestion(document_id, job)

    def list(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb: UUID,
        after: UUID | None,
        limit: int,
    ) -> list[Document]:
        with self._scope(actor, workspace, kb) as connection:
            rows = connection.execute(
                text(
                    f"SELECT {_DOCUMENT_COLUMNS} "
                    f"FROM knowledge_engine.documents {_SCOPE} "
                    "AND (CAST(:after AS uuid) IS NULL OR id > CAST(:after AS uuid)) "
                    "ORDER BY id LIMIT :limit"
                ),
                {"workspace": workspace, "kb": kb, "after": after, "limit": limit},
            )
            records = [_document(row) for row in rows]
            if not records and isinstance(actor, ServicePrincipal):
                # RLS hides rows from a key revoked mid-request; report that.
                _require_service_access(connection, actor, workspace, write=False)
            return records

    def get(
        self, actor: WorkspaceActor, workspace: UUID, kb: UUID, document: UUID
    ) -> Document:
        with self._scope(actor, workspace, kb) as connection:
            return self._get(connection, workspace, kb, document)

    def _get(
        self, connection: Connection, workspace: UUID, kb: UUID, document: UUID
    ) -> Document:
        return _document(
            connection.execute(
                text(
                    f"SELECT {_DOCUMENT_COLUMNS} "
                    f"FROM knowledge_engine.documents {_SCOPE} "
                    "AND id = :document"
                ),
                {"workspace": workspace, "kb": kb, "document": document},
            ).one_or_none()
        )

    def job(
        self, actor: WorkspaceActor, workspace: UUID, kb: UUID, job_id: UUID
    ) -> IngestionJob:
        with self._scope(actor, workspace, kb) as connection:
            row = connection.execute(
                text(
                    f"SELECT {_JOB_COLUMNS} "
                    f"FROM knowledge_engine.ingestion_jobs {_SCOPE} "
                    "AND id = :job AND kind = 'index'"
                ),
                {"workspace": workspace, "kb": kb, "job": job_id},
            ).one_or_none()
            if row is None:
                raise WorkspaceNotFound("Ingestion job not found")
            return IngestionJob(**row._mapping)

    def reindex(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb: UUID,
        document: UUID,
        request_key: str,
    ) -> QueuedIngestion:
        params = {
            "workspace": workspace,
            "kb": kb,
            "document": document,
            "key": request_key,
        }
        with self._scope(actor, workspace, kb, write=True) as connection:
            self._get(connection, workspace, kb, document)
            job = _operation(
                connection,
                "SELECT knowledge_engine.ingestion_reindex_replay("
                ":workspace, :kb, :document, :key)",
                params,
            )
            if job is None:
                job = _operation(
                    connection,
                    "SELECT knowledge_engine.ingestion_queue("
                    ":workspace, :kb, :document, :version, :key)",
                    {
                        **params,
                        "version": _executable_version(
                            connection, workspace, kb, self.embeddings
                        ),
                    },
                )
        return QueuedIngestion(document, job)

    def delete(
        self, actor: WorkspaceActor, workspace: UUID, kb: UUID, document: UUID
    ) -> None:
        with self._scope(actor, workspace, kb, write=True) as connection:
            _operation(
                connection,
                "SELECT knowledge_engine.ingestion_delete("
                ":workspace, :kb, :document, false)",
                {"workspace": workspace, "kb": kb, "document": document},
            )
