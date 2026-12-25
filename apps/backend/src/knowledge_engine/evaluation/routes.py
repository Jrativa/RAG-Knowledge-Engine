from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from sqlalchemy import Engine

from knowledge_engine.evaluation.models import (
    CreateDataset,
    Dataset,
    DatasetVersion,
    PublishVersion,
    Report,
    ReportSummary,
    RunRequest,
)
from knowledge_engine.evaluation.repository import Evaluations
from knowledge_engine.evaluation.runner import (
    EvaluationRunner,
    EvaluationUnavailable,
    InvalidEvaluation,
)
from knowledge_engine.identity.principal import Principal
from knowledge_engine.identity.routes import AUTH_RESPONSES, PrincipalAuthenticator
from knowledge_engine.workspaces.routes import (
    PageSize,
    WorkspaceRoute,
    workspace_actor,
    workspace_call,
)


def create_evaluation_router(
    engine: Engine, authenticate: PrincipalAuthenticator, runner: EvaluationRunner
) -> APIRouter:
    router = APIRouter(
        prefix="/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}",
        tags=["evaluations"],
        route_class=WorkspaceRoute,
        responses=AUTH_RESPONSES,
    )

    def repository(
        workspace_id: UUID,
        kb_id: UUID,
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Evaluations:
        return Evaluations(
            engine, workspace_actor(principal, workspace_id), workspace_id, kb_id
        )

    scoped = Depends(workspace_call(repository))

    @router.post("/evaluation-datasets", status_code=201)
    @workspace_call
    def create_dataset(
        request: CreateDataset, repo: Evaluations = scoped
    ) -> DatasetVersion:
        return repo.create_dataset(request.name, request)

    @router.get("/evaluation-datasets")
    @workspace_call
    def list_datasets(
        repo: Evaluations = scoped, limit: PageSize = 50, after: UUID | None = None
    ) -> list[Dataset]:
        return repo.list_datasets(after, limit)

    @router.post("/evaluation-datasets/{dataset_id}/versions", status_code=201)
    @workspace_call
    def publish_version(
        dataset_id: UUID, request: PublishVersion, repo: Evaluations = scoped
    ) -> DatasetVersion:
        return repo.publish(dataset_id, request.expected_version, request)

    @router.get("/evaluation-datasets/{dataset_id}/versions/{version}")
    @workspace_call
    def read_version(
        dataset_id: UUID,
        version: Annotated[int, Path(ge=1, le=2147483647)],
        repo: Evaluations = scoped,
    ) -> DatasetVersion:
        return repo.version(dataset_id, version)

    @router.post("/evaluations", status_code=201)
    @workspace_call
    def run_evaluation(request: RunRequest, repo: Evaluations = scoped) -> Report:
        try:
            return runner.run(repo, request)
        except InvalidEvaluation as error:
            raise HTTPException(422, str(error)) from None
        except EvaluationUnavailable as error:
            raise HTTPException(503, str(error)) from None

    @router.get("/evaluations")
    @workspace_call
    def list_reports(
        repo: Evaluations = scoped, limit: PageSize = 50, after: UUID | None = None
    ) -> list[ReportSummary]:
        return repo.list_reports(after, limit)

    @router.get("/evaluations/{report_id}")
    @workspace_call
    def read_report(report_id: UUID, repo: Evaluations = scoped) -> Report:
        return repo.report(report_id)

    @router.get("/evaluations/{report_id}/export", response_model=Report)
    @workspace_call
    def export_report(
        report_id: UUID, response: Response, repo: Evaluations = scoped
    ) -> Report:
        report = repo.report(report_id)
        response.headers["Content-Disposition"] = (
            f'attachment; filename="evaluation-{report.id}.json"'
        )
        response.headers["Cache-Control"] = "no-store"
        return report

    return router
