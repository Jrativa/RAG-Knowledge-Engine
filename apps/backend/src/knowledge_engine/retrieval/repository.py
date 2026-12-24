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
from knowledge_engine.workspaces.repository import (
    WorkspaceActor,
    workspace_transaction,
)

_FILTER_ARGS = (
    "CAST(:documents AS uuid[]), :media, :created_from, :created_before, :limit"
)
_DENSE = (
    "SELECT d.*, NULL::double precision AS lexical_score "
    "FROM knowledge_engine.dense_search("
    ":workspace, :kb, :model, :revision, :dimensions, CAST(:vector AS public.vector), "
    f"{_FILTER_ARGS}) AS d"
)
_LEXICAL = (
    "SELECT l.document_id, l.generation_id, l.indexing_version, l.ordinal, "
    "l.filename, l.content_type, l.content, NULL::double precision AS dense_score, "
    "l.lexical_score FROM knowledge_engine.lexical_search("
    f":workspace, :kb, :query, {_FILTER_ARGS}) AS l"
)
_DENSE_ORDER = " ORDER BY dense_score DESC, document_id, generation_id, ordinal"
_LEXICAL_ORDER = " ORDER BY lexical_score DESC, document_id, generation_id, ordinal"
# Both functions are STABLE and share the statement snapshot and workspace context.
_HYBRID = (
    f"{_DENSE} UNION ALL {_LEXICAL} "
    "ORDER BY dense_score DESC NULLS LAST, lexical_score DESC NULLS LAST, "
    "document_id, generation_id, ordinal"
)


class CandidateSearch:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def search(
        self,
        actor: WorkspaceActor,
        workspace: UUID,
        kb: UUID,
        filters: MetadataFilters,
        limit: int,
        *,
        dense: tuple[ModelIdentity, list[float]] | None = None,
        lexical: str | None = None,
    ) -> list[SearchHit]:
        params: dict[str, object] = {
            "workspace": workspace,
            "kb": kb,
            "documents": list(filters.document_ids)
            if filters.document_ids is not None
            else None,
            "media": filters.content_type,
            "created_from": filters.created_from,
            "created_before": filters.created_before,
            "limit": limit,
        }
        if dense is not None:
            model, vector = dense
            params.update(
                model=model.id,
                revision=model.revision,
                dimensions=model.dimensions,
                vector=json.dumps(vector, allow_nan=False),
            )
        if lexical is not None:
            params["query"] = lexical

        if dense is not None and lexical is not None:
            statement = _HYBRID
        elif lexical is not None:
            statement = _LEXICAL + _LEXICAL_ORDER
        elif dense is not None:
            statement = _DENSE + _DENSE_ORDER
        else:
            raise ValueError("At least one candidate source is required")

        with workspace_transaction(self.engine, actor, workspace) as connection:
            try:
                rows = connection.execute(text(statement), params)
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
                        lexical_score=row.lexical_score,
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
