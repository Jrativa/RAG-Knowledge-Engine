"""Execute queued evaluation runs as the human or service key that asked.

The worker uses the runtime database role and sets the requester's context
in every transaction, so membership, roles, scopes, and key revocation are
checked again throughout the run, exactly as for an API request.
"""

import logging
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, text

from knowledge_engine.evaluation.models import RunError, RunRequest
from knowledge_engine.evaluation.repository import Evaluations
from knowledge_engine.evaluation.runner import (
    EvaluationRunner,
    EvaluationTimeLimit,
    InvalidEvaluation,
)
from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.service_accounts.models import InvalidServiceCredential
from knowledge_engine.workspaces.models import (
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceNotFound,
)
from knowledge_engine.workspaces.repository import WorkspaceActor

logger = logging.getLogger(__name__)


class LeaseLost(Exception):
    """Another worker took over the run; discard this attempt's report."""


def requester(claimed: Mapping[str, Any]) -> WorkspaceActor:
    if claimed["service_key_id"] is not None:
        return ServicePrincipal(
            UUID(claimed["service_account_id"]),
            UUID(claimed["workspace_id"]),
            UUID(claimed["service_key_id"]),
        )
    return UUID(claimed["requested_by"])


def _failure(error: Exception) -> tuple[RunError, bool]:
    """Map an exception to a stored error code and whether to retry."""
    if isinstance(error, InvalidEvaluation):
        return "invalid_evaluation", False
    if isinstance(error, WorkspaceConflict):
        return "corpus_changed", False
    if isinstance(
        error, WorkspaceForbidden | WorkspaceNotFound | InvalidServiceCredential
    ):
        return "access_revoked", False
    if isinstance(error, EvaluationTimeLimit):
        return "time_limit", False
    # Database outages, an occupied model, or anything unexpected.
    return "evaluation_failed", True


class EvaluationWorker:
    def __init__(self, engine: Engine, runner: EvaluationRunner) -> None:
        self.engine = engine
        self.runner = runner

    def dispatch(self, publish: Callable[[UUID], None]) -> None:
        claim = uuid4()
        with self.engine.begin() as connection:
            ids = connection.scalars(
                text("SELECT knowledge_engine.evaluation_run_dispatch(:claim)"),
                {"claim": claim},
            ).all()
        for run in ids:
            publish(run)
            with self.engine.begin() as connection:
                connection.execute(
                    text(
                        "SELECT knowledge_engine.evaluation_run_dispatch_ack("
                        ":run, :claim)"
                    ),
                    {"run": run, "claim": claim},
                )

    def process(self, run: UUID) -> bool:
        lease = uuid4()
        with self.engine.begin() as connection:
            claimed = connection.scalar(
                text("SELECT knowledge_engine.evaluation_run_claim(:run, :lease)"),
                {"run": run, "lease": lease},
            )
        if claimed is None:
            return False

        def finish(connection: Connection, report: UUID) -> None:
            if not self._finish(connection, run, lease, report=report):
                raise LeaseLost

        repository = Evaluations(
            self.engine,
            requester(claimed),
            UUID(claimed["workspace_id"]),
            UUID(claimed["knowledge_base_id"]),
        )
        request = RunRequest.model_validate(
            {
                "dataset_id": claimed["dataset_id"],
                "dataset_version": claimed["dataset_version"],
                "configurations": claimed["configurations"],
            }
        )
        try:
            self.runner.execute(repository, request, on_saved=finish)
        except LeaseLost:
            logger.warning("Evaluation run lease lost", extra={"run_id": str(run)})
            return False
        except Exception as error:
            # Only the error code is stored and logged, never exception text,
            # which may quote document content or provider responses.
            return self._fail(run, lease, error)
        return True

    def _fail(self, run: UUID, lease: UUID, error: Exception) -> bool:
        failure, retry = _failure(error)
        with self.engine.begin() as connection:
            applied = self._finish(connection, run, lease, failure=failure, retry=retry)
        logger.warning(
            "Evaluation run failed",
            extra={"run_id": str(run), "outcome": failure, "retry": retry},
        )
        return applied

    @staticmethod
    def _finish(
        connection: Connection,
        run: UUID,
        lease: UUID,
        *,
        report: UUID | None = None,
        failure: str | None = None,
        retry: bool = False,
    ) -> bool:
        return (
            connection.scalar(
                text(
                    "SELECT knowledge_engine.evaluation_run_finish("
                    ":run, :lease, :report, :failure, :retry)"
                ),
                {
                    "run": run,
                    "lease": lease,
                    "report": report,
                    "failure": failure,
                    "retry": retry,
                },
            )
            is True
        )
