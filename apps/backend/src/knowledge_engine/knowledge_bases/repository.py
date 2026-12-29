from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, Row, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.sql.elements import TextClause

from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.knowledge_bases.models import (
    IndexingConfig,
    IndexingProfile,
    KnowledgeBase,
    QueryRewrite,
    RankingMode,
    RetrievalConfig,
    RetrievalStrategy,
)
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

_KB_COLUMNS = (
    "id, workspace_id, name, description, current_indexing_version, "
    "created_at, updated_at"
)
_PROFILE_COLUMNS = (
    "workspace_id, knowledge_base_id, version, embedding_model_id, "
    "embedding_model_revision, embedding_dimensions, "
    "chunk_size, chunk_overlap, chunk_unit, created_at"
)
_KB_SCOPE = "WHERE workspace_id = :workspace AND id = :kb"
_PROFILE_SCOPE = "WHERE workspace_id = :workspace AND knowledge_base_id = :kb"
_VERSION_VALUES = (
    ":model_id, :revision, :dimensions, :chunk_size, :chunk_overlap, :chunk_unit"
)


def _kb(row: Row[Any] | None) -> KnowledgeBase:
    if row is None:
        raise WorkspaceNotFound("Knowledge base not found")
    return KnowledgeBase(
        id=row.id,
        workspace_id=row.workspace_id,
        name=row.name,
        description=row.description,
        current_indexing_version=row.current_indexing_version,
        created_at=row.created_at.astimezone(UTC),
        updated_at=row.updated_at.astimezone(UTC),
    )


def _profile(row: Row[Any] | None) -> IndexingProfile:
    if row is None:
        raise WorkspaceNotFound("Indexing profile not found")
    return IndexingProfile(
        workspace_id=row.workspace_id,
        knowledge_base_id=row.knowledge_base_id,
        version=row.version,
        config=IndexingConfig(
            row.embedding_model_id,
            row.embedding_model_revision,
            row.embedding_dimensions,
            row.chunk_size,
            row.chunk_overlap,
            row.chunk_unit,
        ),
        created_at=row.created_at.astimezone(UTC),
    )


def _get_kb(conn: Connection, workspace_id: UUID, kb_id: UUID) -> KnowledgeBase:
    return _kb(
        conn.execute(
            text(
                f"SELECT {_KB_COLUMNS} FROM knowledge_engine.knowledge_bases "
                f"{_KB_SCOPE}"
            ),
            {"workspace": workspace_id, "kb": kb_id},
        ).one_or_none()
    )


def _version_params(config: IndexingConfig) -> dict[str, str | int]:
    return {
        "model_id": config.embedding_model_id,
        "revision": config.embedding_model_revision,
        "dimensions": config.embedding_dimensions,
        "chunk_size": config.chunk_size,
        "chunk_overlap": config.chunk_overlap,
        "chunk_unit": config.chunk_unit,
    }


def _mutate_profile(
    conn: Connection, statement: TextClause, params: dict[str, Any]
) -> Any:
    try:
        return conn.scalar(statement, params)
    except DBAPIError as error:
        state = getattr(error.orig, "sqlstate", None)
        if state == "KE403":
            raise WorkspaceForbidden("Insufficient workspace permissions") from None
        if state == "KE404":
            raise WorkspaceNotFound("Knowledge base not found") from None
        if state == "KE409":
            raise WorkspaceConflict("Expected indexing version is stale") from None
        raise


def _require_service_write(conn: Connection, workspace: UUID) -> None:
    require_service_scope(conn, workspace, Permission.KNOWLEDGE_BASES_WRITE)


def _require_read(conn: Connection, actor: WorkspaceActor, workspace: UUID) -> None:
    if isinstance(actor, ServicePrincipal):
        if actor.workspace_id != workspace:
            raise WorkspaceNotFound("Workspace not found")
        require_service_scope(conn, workspace, Permission.KNOWLEDGE_BASES_READ)
    else:
        require_workspace_action(
            conn, workspace, Permission.KNOWLEDGE_BASES_READ, write=False
        )


class KnowledgeBases:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _item(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb_id: UUID,
        permission: Permission = Permission.KNOWLEDGE_BASES_READ,
    ) -> Iterator[tuple[Connection, KnowledgeBase]]:
        with workspace_transaction(self.engine, actor, workspace) as conn:
            _require_read(conn, actor, workspace)
            service = isinstance(actor, ServicePrincipal)
            if service and permission == Permission.KNOWLEDGE_BASES_DELETE:
                raise WorkspaceForbidden("Insufficient workspace permissions")
            if service and permission == Permission.KNOWLEDGE_BASES_UPDATE:
                _require_service_write(conn, workspace)
            kb = _get_kb(conn, workspace, kb_id)
            if not service and permission != Permission.KNOWLEDGE_BASES_READ:
                require_workspace_action(conn, workspace, permission, write=True)
            yield conn, kb

    def create(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        name: str,
        description: str | None,
        indexing: IndexingConfig,
        retrieval: RetrievalConfig,
    ) -> KnowledgeBase:
        with workspace_transaction(self.engine, actor, workspace) as conn:
            if isinstance(actor, ServicePrincipal):
                _require_read(conn, actor, workspace)
                _require_service_write(conn, workspace)
            else:
                require_workspace_action(
                    conn, workspace, Permission.KNOWLEDGE_BASES_CREATE, write=True
                )
            kb_id = _mutate_profile(
                conn,
                text(
                    "SELECT knowledge_engine.create_knowledge_base("
                    f":workspace, :name, :description, :top_k, {_VERSION_VALUES})"
                ),
                {
                    "workspace": workspace,
                    "name": name,
                    "description": description,
                    "top_k": retrieval.top_k,
                    **_version_params(indexing),
                },
            )
            if retrieval != RetrievalConfig(retrieval.top_k):
                conn.execute(
                    text(
                        "UPDATE knowledge_engine.knowledge_bases "
                        "SET ranking_mode = :mode, retrieval_strategy = :strategy, "
                        f"query_rewrite = :rewrite {_KB_SCOPE}"
                    ),
                    {
                        "workspace": workspace,
                        "kb": kb_id,
                        "mode": retrieval.ranking_mode,
                        "strategy": retrieval.strategy,
                        "rewrite": retrieval.query_rewrite,
                    },
                )
            return _get_kb(conn, workspace, kb_id)

    def list_own(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        after: UUID | None,
        size: int,
    ) -> list[KnowledgeBase]:
        with workspace_transaction(self.engine, actor, workspace) as conn:
            _require_read(conn, actor, workspace)
            rows = conn.execute(
                text(
                    f"SELECT {_KB_COLUMNS} FROM knowledge_engine.knowledge_bases "
                    "WHERE workspace_id = :workspace "
                    "AND (CAST(:after AS uuid) IS NULL OR id > CAST(:after AS uuid)) "
                    "ORDER BY id LIMIT :size"
                ),
                {"workspace": workspace, "after": after, "size": size},
            )
            records = [_kb(row) for row in rows]
            if not records and isinstance(actor, ServicePrincipal):
                # RLS hides rows from a key revoked mid-request; report that.
                _require_read(conn, actor, workspace)
            return records

    def get(self, actor: WorkspaceActor, workspace: UUID, kb_id: UUID) -> KnowledgeBase:
        with self._item(actor, workspace, kb_id) as (_, kb):
            return kb

    def update(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb_id: UUID,
        *,
        name: str | None,
        description: str | None,
        set_description: bool,
    ) -> KnowledgeBase:
        with self._item(actor, workspace, kb_id, Permission.KNOWLEDGE_BASES_UPDATE) as (
            conn,
            _,
        ):
            row = conn.execute(
                text(
                    "UPDATE knowledge_engine.knowledge_bases "
                    "SET name = coalesce(:name, name), "
                    "description = CASE WHEN :set_description "
                    "THEN CAST(:description AS text) "
                    f"ELSE description END {_KB_SCOPE} RETURNING {_KB_COLUMNS}"
                ),
                {
                    "workspace": workspace,
                    "kb": kb_id,
                    "name": name,
                    "description": description,
                    "set_description": set_description,
                },
            ).one_or_none()
            return _kb(row)

    def delete(self, actor: UUID, workspace: UUID, kb_id: UUID) -> None:
        with self._item(actor, workspace, kb_id, Permission.KNOWLEDGE_BASES_DELETE) as (
            conn,
            _,
        ):
            try:
                deleted = conn.scalar(
                    text(
                        "DELETE FROM knowledge_engine.knowledge_bases "
                        f"{_KB_SCOPE} RETURNING id"
                    ),
                    {"workspace": workspace, "kb": kb_id},
                )
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) == "23503":
                    raise WorkspaceConflict(
                        "Delete and process cleanup for the documents first"
                    ) from None
                raise
            if deleted is None:
                raise WorkspaceNotFound("Knowledge base not found")

    def retrieval(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb_id: UUID,
    ) -> RetrievalConfig:
        with self._item(actor, workspace, kb_id) as (conn, _):
            row = conn.execute(
                text(
                    "SELECT retrieval_top_k, ranking_mode, retrieval_strategy, "
                    "query_rewrite "
                    f"FROM knowledge_engine.knowledge_bases {_KB_SCOPE}"
                ),
                {"workspace": workspace, "kb": kb_id},
            ).one_or_none()
            if row is None:
                raise WorkspaceNotFound("Knowledge base not found")
            return RetrievalConfig(*row)

    def replace_retrieval(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb_id: UUID,
        top_k: int,
        ranking_mode: RankingMode | None = None,
        strategy: RetrievalStrategy | None = None,
        query_rewrite: QueryRewrite | None = None,
    ) -> RetrievalConfig:
        with self._item(actor, workspace, kb_id, Permission.KNOWLEDGE_BASES_UPDATE) as (
            conn,
            _,
        ):
            row = conn.execute(
                text(
                    "UPDATE knowledge_engine.knowledge_bases "
                    "SET retrieval_top_k = :top_k, "
                    "ranking_mode = coalesce(:mode, ranking_mode), "
                    "retrieval_strategy = coalesce(:strategy, retrieval_strategy), "
                    "query_rewrite = coalesce(:rewrite, query_rewrite) "
                    f"{_KB_SCOPE} RETURNING retrieval_top_k, ranking_mode, "
                    "retrieval_strategy, query_rewrite"
                ),
                {
                    "workspace": workspace,
                    "kb": kb_id,
                    "top_k": top_k,
                    "mode": ranking_mode,
                    "strategy": strategy,
                    "rewrite": query_rewrite,
                },
            ).one_or_none()
            if row is None:
                raise WorkspaceNotFound("Knowledge base not found")
            return RetrievalConfig(*row)

    def profile(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb_id: UUID,
        version: int | None = None,
    ) -> IndexingProfile:
        with self._item(actor, workspace, kb_id) as (conn, kb):
            return self._read_profile(
                conn, workspace, kb_id, version or kb.current_indexing_version
            )

    def publish(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb_id: UUID,
        expected_version: int,
        indexing: IndexingConfig,
    ) -> IndexingProfile:
        with self._item(actor, workspace, kb_id, Permission.KNOWLEDGE_BASES_UPDATE) as (
            conn,
            _,
        ):
            new_version = _mutate_profile(
                conn,
                text(
                    "SELECT knowledge_engine.publish_indexing_profile("
                    f":workspace, :kb, :expected_version, {_VERSION_VALUES})"
                ),
                {
                    "workspace": workspace,
                    "kb": kb_id,
                    "expected_version": expected_version,
                    **_version_params(indexing),
                },
            )
            return self._read_profile(conn, workspace, kb_id, new_version)

    def profiles(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb_id: UUID,
        after: int,
        size: int,
    ) -> list[IndexingProfile]:
        with self._item(actor, workspace, kb_id) as (conn, _):
            rows = conn.execute(
                text(
                    f"SELECT {_PROFILE_COLUMNS} "
                    "FROM knowledge_engine.knowledge_base_indexing_profiles "
                    f"{_PROFILE_SCOPE} AND version > :after "
                    "ORDER BY version LIMIT :size"
                ),
                {"workspace": workspace, "kb": kb_id, "after": after, "size": size},
            )
            return [_profile(row) for row in rows]

    @staticmethod
    def _read_profile(
        conn: Connection,
        workspace: UUID,
        kb_id: UUID,
        version: int,
    ) -> IndexingProfile:
        return _profile(
            conn.execute(
                text(
                    f"SELECT {_PROFILE_COLUMNS} "
                    "FROM knowledge_engine.knowledge_base_indexing_profiles "
                    f"{_PROFILE_SCOPE} AND version = :version"
                ),
                {"workspace": workspace, "kb": kb_id, "version": version},
            ).one_or_none()
        )
