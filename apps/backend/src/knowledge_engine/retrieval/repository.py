import json
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from knowledge_engine.retrieval.models import (
    Citation,
    MetadataFilters,
    ModelIdentity,
    SearchHit,
)
from knowledge_engine.workspaces.models import WorkspaceConflict, WorkspaceNotFound
from knowledge_engine.workspaces.repository import workspace_transaction


class DenseSearch:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def search(
        self,
        actor: UUID,
        workspace: UUID,
        kb: UUID,
        model: ModelIdentity,
        vector: list[float],
        filters: MetadataFilters,
        limit: int,
    ) -> list[SearchHit]:
        with workspace_transaction(self.engine, actor, workspace) as connection:
            try:
                rows = connection.execute(
                    text(
                        "SELECT * FROM knowledge_engine.dense_search("
                        ":workspace, :kb, :model, :revision, :dimensions, "
                        "CAST(:vector AS public.vector), CAST(:documents AS uuid[]), "
                        ":media, :created_from, :created_before, :limit)"
                    ),
                    {
                        "workspace": workspace,
                        "kb": kb,
                        "model": model.id,
                        "revision": model.revision,
                        "dimensions": model.dimensions,
                        "vector": json.dumps(vector, allow_nan=False),
                        "documents": list(filters.document_ids)
                        if filters.document_ids is not None
                        else None,
                        "media": filters.content_type,
                        "created_from": filters.created_from,
                        "created_before": filters.created_before,
                        "limit": limit,
                    },
                )
                return [
                    SearchHit(
                        citation=Citation(
                            f"{row.document_id}:{row.generation_id}:{row.ordinal}",
                            row.document_id,
                            row.generation_id,
                            row.indexing_version,
                            row.ordinal,
                            row.filename,
                            row.content_type,
                        ),
                        content=row.content,
                        dense_score=row.dense_score,
                    )
                    for row in rows
                ]
            except DBAPIError as error:
                state = getattr(error.orig, "sqlstate", None)
                if state == "KE404":
                    raise WorkspaceNotFound("Knowledge base not found") from None
                if state == "KE409":
                    raise WorkspaceConflict(
                        "The active indexing model changed"
                    ) from None
                raise
