import hashlib
import json
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from time import monotonic
from uuid import UUID

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from knowledge_engine.evaluation.models import (
    CorpusDocument,
    Dataset,
    DatasetContent,
    DatasetVersion,
    EvaluationRun,
    Experiment,
    Report,
    ReportSummary,
)
from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.retrieval.models import Citation, SearchHit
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

_SCOPE = "workspace_id = :workspace AND knowledge_base_id = :kb"
_SERVICE_READ = (Permission.KNOWLEDGE_BASES_READ, Permission.EVALUATIONS_READ)
# Running an evaluation also retrieves, so writes need retrieval:query.
_SERVICE_WRITE = (
    Permission.KNOWLEDGE_BASES_READ,
    Permission.RETRIEVAL_QUERY,
    Permission.EVALUATIONS_READ,
    Permission.EVALUATIONS_WRITE,
)


MAX_ACTIVE_RUNS = 5
_RUN_COLUMNS = (
    "id, dataset_id, dataset_version, configurations, status, attempts, "
    "error_code, report_id, created_at, started_at, finished_at"
)

# Runs inside the report transaction once the report row exists.
type ReportSaved = Callable[[Connection, UUID], None]


class EvaluationDeadlineExceeded(Exception):
    pass


class TooManyActiveRuns(Exception):
    pass


def digest(payload: object) -> str:
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


class Evaluations:
    def __init__(
        self, engine: Engine, actor: WorkspaceActor, workspace: UUID, kb: UUID
    ) -> None:
        self.engine = engine
        self.actor = actor
        self.workspace = workspace
        self.kb = kb
        self.scope = {"workspace": workspace, "kb": kb}

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[Connection]:
        with workspace_transaction(self.engine, self.actor, self.workspace) as conn:
            if isinstance(self.actor, ServicePrincipal):
                self._authorize_service(conn, self.actor, write=write)
            else:
                require_workspace_action(
                    conn, self.workspace, Permission.KNOWLEDGE_BASES_READ, write=False
                )
            if (
                conn.scalar(
                    text(
                        "SELECT id FROM knowledge_engine.knowledge_bases "
                        "WHERE workspace_id = :workspace AND id = :kb"
                    ),
                    self.scope,
                )
                is None
            ):
                raise WorkspaceNotFound("Knowledge base not found")
            if write and not isinstance(self.actor, ServicePrincipal):
                require_workspace_action(
                    conn, self.workspace, Permission.KNOWLEDGE_BASES_UPDATE, write=True
                )
            try:
                yield conn
            except DBAPIError as error:
                state = getattr(error.orig, "sqlstate", None)
                if state == "KE404":
                    raise WorkspaceNotFound("Resource not found") from None
                if state == "KE403":
                    raise WorkspaceForbidden(
                        "Insufficient workspace permissions"
                    ) from None
                raise

    def _authorize_service(
        self, conn: Connection, actor: ServicePrincipal, *, write: bool
    ) -> None:
        if actor.workspace_id != self.workspace:
            raise WorkspaceNotFound("Workspace not found")
        for scope in _SERVICE_WRITE if write else _SERVICE_READ:
            require_service_scope(conn, self.workspace, scope)
        # Lock the workspace and account like the human write path does, so
        # dataset publications serialize and revocation cannot interleave.
        if write and not conn.scalar(
            text(
                "SELECT knowledge_engine.service_write_allows("
                ":workspace, CAST(:scopes AS text[]))"
            ),
            {"workspace": self.workspace, "scopes": [s.value for s in _SERVICE_WRITE]},
        ):
            raise WorkspaceForbidden("Insufficient workspace permissions")

    def _recheck_empty(self, conn: Connection, records: Sequence[object]) -> None:
        # RLS hides rows from a key revoked mid-request; report that instead.
        if not records and isinstance(self.actor, ServicePrincipal):
            self._authorize_service(conn, self.actor, write=False)

    def _corpus(
        self, conn: Connection, docs: list[UUID], *, lock: bool = False
    ) -> list[CorpusDocument]:
        rows = conn.execute(
            text(
                "SELECT * FROM knowledge_engine.evaluation_corpus("
                ":workspace, :kb, CAST(:docs AS uuid[]), :lock)"
            ),
            {**self.scope, "docs": docs, "lock": lock},
        )
        return [CorpusDocument.model_validate(row) for row in rows.mappings()]

    def _check(
        self,
        conn: Connection,
        version: DatasetVersion,
        indexing_version: int,
        *,
        lock: bool = False,
    ) -> None:
        docs = [doc.document_id for doc in version.corpus]
        current = self._corpus(conn, docs, lock=lock)
        active = conn.scalar(
            text(
                "SELECT current_indexing_version FROM knowledge_engine.knowledge_bases "
                "WHERE workspace_id = :workspace AND id = :kb"
            ),
            self.scope,
        )
        if current != version.corpus or active != indexing_version:
            raise WorkspaceConflict("Evaluation corpus or indexing profile has changed")

    def check(self, version: DatasetVersion, indexing_version: int) -> None:
        with self._transaction(write=True) as conn:
            self._check(conn, version, indexing_version)

    def create_dataset(self, name: str, content: DatasetContent) -> DatasetVersion:
        with self._transaction(write=True) as conn:
            dataset_id = conn.scalar(
                text(
                    "INSERT INTO knowledge_engine.evaluation_datasets "
                    "(workspace_id, knowledge_base_id, name) "
                    "VALUES (:workspace, :kb, :name) "
                    "RETURNING id"
                ),
                {**self.scope, "name": name},
            )
            assert isinstance(dataset_id, UUID)
            return self._insert_version(conn, dataset_id, 1, content)

    def publish(
        self, dataset: UUID, expected: int, content: DatasetContent
    ) -> DatasetVersion:
        # The write authorization helper locks the workspace, serializing publications.
        with self._transaction(write=True) as conn:
            latest = conn.scalar(
                text(
                    "SELECT max(version) "
                    "FROM knowledge_engine.evaluation_dataset_versions "
                    f"WHERE {_SCOPE} AND dataset_id = :dataset"
                ),
                {**self.scope, "dataset": dataset},
            )
            if latest is None:
                raise WorkspaceNotFound("Evaluation dataset not found")
            if latest != expected or expected >= 2147483647:
                raise WorkspaceConflict("Dataset version changed")
            return self._insert_version(conn, dataset, expected + 1, content)

    def _insert_version(
        self, conn: Connection, dataset: UUID, version: int, content: DatasetContent
    ) -> DatasetVersion:
        corpus = self._corpus(conn, content.document_ids, lock=True)
        if len(corpus) != len(content.document_ids):
            raise WorkspaceNotFound("Corpus contains unavailable documents")
        manifest = [doc.model_dump(mode="json") for doc in corpus]
        cases = [case.model_dump(mode="json") for case in content.cases]
        row = (
            conn.execute(
                text(
                    "INSERT INTO knowledge_engine.evaluation_dataset_versions "
                    "(workspace_id, knowledge_base_id, dataset_id, version, "
                    "digest, corpus, cases) "
                    "VALUES (:workspace, :kb, :dataset, :version, :digest, "
                    "CAST(:corpus AS jsonb), CAST(:cases AS jsonb)) "
                    "RETURNING dataset_id, version, digest, corpus, cases, created_at"
                ),
                {
                    **self.scope,
                    "dataset": dataset,
                    "version": version,
                    "digest": digest({"corpus": manifest, "cases": cases}),
                    "corpus": json.dumps(manifest),
                    "cases": json.dumps(cases),
                },
            )
            .mappings()
            .one()
        )
        return DatasetVersion.model_validate(row)

    def list_datasets(self, after: UUID | None, limit: int) -> list[Dataset]:
        with self._transaction() as conn:
            rows = conn.execute(
                text("""
                    SELECT d.id, d.name, d.created_at, max(v.version) AS latest_version
                    FROM knowledge_engine.evaluation_datasets d
                    JOIN knowledge_engine.evaluation_dataset_versions v
                      ON (v.workspace_id, v.knowledge_base_id, v.dataset_id) =
                         (d.workspace_id, d.knowledge_base_id, d.id)
                    WHERE d.workspace_id = :workspace AND d.knowledge_base_id = :kb
                      AND (CAST(:after AS uuid) IS NULL OR d.id > CAST(:after AS uuid))
                    GROUP BY d.id, d.name, d.created_at ORDER BY d.id LIMIT :limit
                """),
                {**self.scope, "after": after, "limit": limit},
            )
            datasets = [Dataset.model_validate(row) for row in rows.mappings()]
            self._recheck_empty(conn, datasets)
            return datasets

    def version(
        self, dataset: UUID, version: int, *, write: bool = False
    ) -> DatasetVersion:
        with self._transaction(write=write) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT dataset_id, version, digest, corpus, cases, created_at "
                        "FROM knowledge_engine.evaluation_dataset_versions "
                        f"WHERE {_SCOPE} AND dataset_id = :dataset "
                        "AND version = :version"
                    ),
                    {**self.scope, "dataset": dataset, "version": version},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise WorkspaceNotFound("Evaluation dataset version not found")
            return DatasetVersion.model_validate(row)

    def context(
        self, version: DatasetVersion, indexing_version: int
    ) -> list[SearchHit]:
        with self._transaction(write=True) as conn:
            self._check(conn, version, indexing_version, lock=True)
            rows = conn.execute(
                text(
                    "SELECT * FROM knowledge_engine.evaluation_context("
                    ":workspace, :kb, CAST(:docs AS uuid[])) "
                    "ORDER BY document_id, ordinal"
                ),
                {**self.scope, "docs": [doc.document_id for doc in version.corpus]},
            )
            return [
                SearchHit(
                    Citation(
                        f"{row.document_id}:{row.generation_id}:{row.ordinal}",
                        row.document_id,
                        row.generation_id,
                        row.indexing_version,
                        row.ordinal,
                        row.filename,
                        row.content_type,
                    ),
                    row.content,
                    None,
                )
                for row in rows
            ]

    def save(
        self,
        version: DatasetVersion,
        indexing_version: int,
        payload: dict[str, object],
        *,
        deadline: float,
        on_saved: ReportSaved | None = None,
    ) -> Report:
        with self._transaction(write=True) as conn:
            self._check(conn, version, indexing_version, lock=True)
            if monotonic() >= deadline:
                raise EvaluationDeadlineExceeded
            row = (
                conn.execute(
                    text(
                        "INSERT INTO knowledge_engine.evaluation_reports "
                        "(workspace_id, "
                        "knowledge_base_id, dataset_id, dataset_version, report) "
                        "VALUES (:workspace, :kb, :dataset, :version, "
                        "CAST(:report AS jsonb)) "
                        "RETURNING id, dataset_id, dataset_version, report, created_at"
                    ),
                    {
                        **self.scope,
                        "dataset": version.dataset_id,
                        "version": version.version,
                        "report": json.dumps(payload, allow_nan=False),
                    },
                )
                .mappings()
                .one()
            )
            if monotonic() >= deadline:
                raise EvaluationDeadlineExceeded
            if on_saved is not None:
                on_saved(conn, row["id"])
            return Report.model_validate(row)

    def list_reports(self, after: UUID | None, limit: int) -> list[ReportSummary]:
        with self._transaction() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, dataset_id, dataset_version, created_at "
                    "FROM knowledge_engine.evaluation_reports "
                    f"WHERE {_SCOPE} "
                    "AND (CAST(:after AS uuid) IS NULL OR id > CAST(:after AS uuid)) "
                    "ORDER BY id LIMIT :limit"
                ),
                {**self.scope, "after": after, "limit": limit},
            )
            reports = [ReportSummary.model_validate(row) for row in rows.mappings()]
            self._recheck_empty(conn, reports)
            return reports

    def report(self, report_id: UUID) -> Report:
        with self._transaction() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, dataset_id, dataset_version, report, created_at "
                        "FROM knowledge_engine.evaluation_reports "
                        f"WHERE {_SCOPE} AND id = :id"
                    ),
                    {**self.scope, "id": report_id},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise WorkspaceNotFound("Evaluation report not found")
            return Report.model_validate(row)

    def create_run(
        self, version: DatasetVersion, configurations: Sequence[Experiment]
    ) -> EvaluationRun:
        """Queue a run as the current actor, who the worker will act as."""
        human = None if isinstance(self.actor, ServicePrincipal) else self.actor
        service = self.actor if isinstance(self.actor, ServicePrincipal) else None
        # The write authorization locks the workspace, so this count holds.
        with self._transaction(write=True) as conn:
            active = conn.scalar(
                text(
                    "SELECT count(*) FROM knowledge_engine.evaluation_runs "
                    "WHERE workspace_id = :workspace "
                    "AND status IN ('queued', 'running')"
                ),
                self.scope,
            )
            if active is not None and active >= MAX_ACTIVE_RUNS:
                raise TooManyActiveRuns
            row = (
                conn.execute(
                    text(
                        "INSERT INTO knowledge_engine.evaluation_runs "
                        "(workspace_id, knowledge_base_id, dataset_id, "
                        "dataset_version, configurations, requested_by, "
                        "service_account_id, service_key_id) "
                        "VALUES (:workspace, :kb, :dataset, :version, "
                        "CAST(:configurations AS jsonb), :human, :account, :key) "
                        f"RETURNING {_RUN_COLUMNS}"
                    ),
                    {
                        **self.scope,
                        "dataset": version.dataset_id,
                        "version": version.version,
                        "configurations": json.dumps(
                            [item.model_dump(mode="json") for item in configurations]
                        ),
                        "human": human,
                        "account": service.id if service is not None else None,
                        "key": service.key_id if service is not None else None,
                    },
                )
                .mappings()
                .one()
            )
            return EvaluationRun.model_validate(row)

    def list_runs(self, after: UUID | None, limit: int) -> list[EvaluationRun]:
        with self._transaction() as conn:
            rows = conn.execute(
                text(
                    f"SELECT {_RUN_COLUMNS} FROM knowledge_engine.evaluation_runs "
                    f"WHERE {_SCOPE} "
                    "AND (CAST(:after AS uuid) IS NULL OR id > CAST(:after AS uuid)) "
                    "ORDER BY id LIMIT :limit"
                ),
                {**self.scope, "after": after, "limit": limit},
            )
            runs = [EvaluationRun.model_validate(row) for row in rows.mappings()]
            self._recheck_empty(conn, runs)
            return runs

    def run(self, run_id: UUID) -> EvaluationRun:
        with self._transaction() as conn:
            row = (
                conn.execute(
                    text(
                        f"SELECT {_RUN_COLUMNS} FROM knowledge_engine.evaluation_runs "
                        f"WHERE {_SCOPE} AND id = :id"
                    ),
                    {**self.scope, "id": run_id},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise WorkspaceNotFound("Evaluation run not found")
            return EvaluationRun.model_validate(row)
