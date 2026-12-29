"""Queued evaluation runs: API, worker claims, leases, and tenant boundaries."""

from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import DisposableDatabase
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi.testclient import TestClient
from jwt import PyJWK
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_document_processing import INDEXING
from test_evaluation_postgres import _VECTOR, Encoder, Generator, _dataset
from test_identity import AUDIENCE, ISSUER, JWKS_URL
from test_identity import key_pair as key_pair
from test_knowledge_bases_postgres import Scope, _human, _scope
from test_retrieval_postgres import _seed
from test_workspaces_postgres import add_human

from knowledge_engine.evaluation.assembly import create_evaluation_runner
from knowledge_engine.evaluation.runner import EvaluationRunner
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.knowledge_bases.models import RetrievalConfig
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.main import create_app
from knowledge_engine.service_accounts.models import ServiceScope
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workers.evaluation import EvaluationWorker
from knowledge_engine.workspaces.repository import Workspaces, workspace_transaction

pytestmark = [pytest.mark.integration, pytest.mark.evaluation_runs_integration]

_WRITER: list[ServiceScope] = [
    "knowledge_bases:read",
    "retrieval:query",
    "evaluations:read",
    "evaluations:write",
]


@dataclass
class Stack:
    client: TestClient
    worker: EvaluationWorker
    encoder: Encoder
    generator: Generator


@dataclass
class Tenant:
    scope: Scope
    owner: dict[str, str]
    kb: UUID
    doc: UUID
    dataset: str
    runs: str


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("head")
    return disposable_database


@pytest.fixture
def stack(
    database: DisposableDatabase,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Stack]:
    async def keys(_: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    monkeypatch.setattr(JwksCache, "_fetch_keys", keys)
    encoder, generator = Encoder(), Generator()
    app = create_app(
        database.settings,
        AuthSettings(issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL),
        query_encoder=encoder,
        generator=generator,
    )
    runner = create_evaluation_runner(
        database.runtime,
        reranker_enabled=False,
        remote_embedder=None,
        query_encoder=encoder,
        generator=generator,
    )
    with TestClient(app) as client:
        worker = EvaluationWorker(database.runtime, runner)
        yield Stack(client, worker, encoder, generator)


def _tenant(
    database: DisposableDatabase, stack: Stack, key: RSAPrivateKey, cases: int = 1
) -> Tenant:
    scope = _scope(database)
    owner = _human(key, scope.owner_subject)
    kb = KnowledgeBases(database.runtime).create(
        scope.owner_id, scope.workspace_id, "Runs", None, INDEXING, RetrievalConfig(5)
    )
    doc = _seed(database, scope.workspace_id, kb.id, "rotate key run", _VECTOR)
    content = _dataset(doc)
    template = content["cases"][0]  # type: ignore[index]
    content["cases"] = [{**template, "id": f"case-{n}"} for n in range(cases)]
    base = f"{scope.url}/{kb.id}"
    created = stack.client.post(
        f"{base}/evaluation-datasets", headers=owner, json={"name": "QA", **content}
    )
    assert created.status_code == 201, created.text
    return Tenant(
        scope,
        owner,
        kb.id,
        doc,
        created.json()["dataset_id"],
        f"{base}/evaluation-runs",
    )


def _body(tenant: Tenant, *, generation: bool = False) -> dict[str, object]:
    kind = "generation" if generation else "retrieval"
    return {
        "dataset_id": tenant.dataset,
        "dataset_version": 1,
        "configurations": [{"name": "dense", "kind": kind, "top_k": 1}],
    }


def _queue(stack: Stack, tenant: Tenant, headers: dict[str, str]) -> UUID:
    response = stack.client.post(tenant.runs, headers=headers, json=_body(tenant))
    assert response.status_code == 202, response.text
    return UUID(response.json()["id"])


def _state(database: DisposableDatabase, run: UUID) -> dict[str, object]:
    with database.owner.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT status, attempts, error_code, report_id, lease, "
                    "retry_at > statement_timestamp() AS delayed "
                    "FROM knowledge_engine.evaluation_runs WHERE id = :run"
                ),
                {"run": run},
            )
            .mappings()
            .one()
        )
    return dict(row)


def _make_due(database: DisposableDatabase, run: UUID) -> None:
    with database.owner.begin() as connection:
        connection.execute(
            text(
                "UPDATE knowledge_engine.evaluation_runs SET "
                "available_at = statement_timestamp() - interval '1 second', "
                "retry_at = CASE WHEN retry_at IS NULL THEN NULL "
                "ELSE statement_timestamp() - interval '1 second' END, "
                "lease_until = CASE WHEN lease IS NULL THEN NULL "
                "ELSE statement_timestamp() - interval '1 second' END "
                "WHERE id = :run"
            ),
            {"run": run},
        )


def test_run_executes_as_requester_and_links_its_report(
    database: DisposableDatabase,
    stack: Stack,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    tenant = _tenant(database, stack, key_pair[0])
    foreign = _tenant(database, stack, key_pair[0])
    viewer_subject = str(uuid4())
    viewer_id = add_human(database.owner, viewer_subject)
    Workspaces(database.runtime).add_member(
        tenant.scope.owner_id, tenant.scope.workspace_id, viewer_id, "viewer"
    )
    viewer = _human(key_pair[0], viewer_subject)

    assert (
        stack.client.post(tenant.runs, headers=viewer, json=_body(tenant)).status_code
        == 403
    )
    assert (
        stack.client.post(
            tenant.runs, headers=foreign.owner, json=_body(tenant)
        ).status_code
        == 404
    )
    calls = stack.encoder.calls
    response = stack.client.post(tenant.runs, headers=tenant.owner, json=_body(tenant))
    assert response.status_code == 202, response.text
    queued = response.json()
    assert response.headers["Location"] == f"{tenant.runs}/{queued['id']}"
    assert (queued["status"], queued["attempts"], queued["report_id"]) == (
        "queued",
        0,
        None,
    )
    assert queued["configurations"] == [
        {
            "name": "dense",
            "kind": "retrieval",
            "strategy": "dense",
            "ranking_mode": "dense",
            "query_rewrite": "none",
            "top_k": 1,
        }
    ]
    # Queuing does not call any model.
    assert stack.encoder.calls == calls
    run = UUID(queued["id"])

    published: list[UUID] = []
    stack.worker.dispatch(published.append)
    assert run in published
    # The acknowledgement holds the run back for a minute.
    again: list[UUID] = []
    stack.worker.dispatch(again.append)
    assert run not in again

    assert stack.worker.process(run)
    assert stack.encoder.calls == calls + 1
    assert not stack.worker.process(run)
    finished = stack.client.get(f"{tenant.runs}/{run}", headers=viewer).json()
    assert finished["status"] == "succeeded"
    assert finished["attempts"] == 1 and finished["error_code"] is None
    assert finished["started_at"] and finished["finished_at"]
    reports = tenant.runs.replace("evaluation-runs", "evaluations")
    report = stack.client.get(
        f"{reports}/{finished['report_id']}", headers=viewer
    ).json()
    assert report["dataset_id"] == tenant.dataset
    assert report["report"]["experiments"][0]["retrieval_metrics"]["recall_at_k"] == {
        "mean": 1.0,
        "count": 1,
    }

    listed = stack.client.get(tenant.runs, headers=viewer).json()
    assert [item["id"] for item in listed] == [str(run)]
    # Other tenants see neither the run nor the list.
    assert (
        stack.client.get(f"{tenant.runs}/{run}", headers=foreign.owner).status_code
        == 404
    )
    assert stack.client.get(foreign.runs, headers=foreign.owner).json() == []
    assert (
        stack.client.get(f"{foreign.runs}/{run}", headers=foreign.owner).status_code
        == 404
    )


def test_run_size_and_active_run_limits(
    database: DisposableDatabase,
    stack: Stack,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    tenant = _tenant(database, stack, key_pair[0], cases=50)
    body = _body(tenant)
    body["configurations"] = [
        {"name": f"dense-{n}", "kind": "retrieval", "top_k": 1} for n in range(4)
    ]
    # 50 cases x 4 configurations is 200 executions: the synchronous endpoint
    # refuses it, while a queued run accepts it.
    assert (
        stack.client.post(
            tenant.runs.replace("evaluation-runs", "evaluations"),
            headers=tenant.owner,
            json=body,
        ).status_code
        == 422
    )
    small = _tenant(database, stack, key_pair[0])
    runs = [_queue(stack, small, small.owner) for _ in range(5)]
    refused = stack.client.post(small.runs, headers=small.owner, json=_body(small))
    assert refused.status_code == 409
    assert refused.json() == {
        "detail": "Too many evaluation runs are queued or running"
    }
    # A finished run frees a slot.
    assert stack.worker.process(runs[0])
    assert _queue(stack, small, small.owner)
    # Large runs are accepted asynchronously, up to 200 executions.
    accepted = stack.client.post(tenant.runs, headers=tenant.owner, json=body)
    assert accepted.status_code == 202, accepted.text
    # A fifth configuration is outside the request schema.
    body["configurations"].append(  # type: ignore[attr-defined]
        {"name": "dense-5", "kind": "retrieval", "top_k": 1}
    )
    assert (
        stack.client.post(tenant.runs, headers=tenant.owner, json=body).status_code
        == 422
    )


def test_removed_member_and_revoked_key_fail_without_retry(
    database: DisposableDatabase,
    stack: Stack,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    tenant = _tenant(database, stack, key_pair[0])
    workspaces = Workspaces(database.runtime)
    editor_subject = str(uuid4())
    editor_id = add_human(database.owner, editor_subject)
    workspaces.add_member(
        tenant.scope.owner_id, tenant.scope.workspace_id, editor_id, "editor"
    )
    editor = _human(key_pair[0], editor_subject)
    by_editor = _queue(stack, tenant, editor)
    workspaces.remove_member(
        tenant.scope.owner_id, tenant.scope.workspace_id, editor_id
    )

    accounts = ServiceAccounts(database.runtime)
    account = accounts.create(
        tenant.scope.owner_id, tenant.scope.workspace_id, "CI", None, _WRITER
    )
    reader_scopes: list[ServiceScope] = ["knowledge_bases:read", "evaluations:read"]
    issued = [
        accounts.issue(
            tenant.scope.owner_id, tenant.scope.workspace_id, account.id, scopes, 1
        )
        for scopes in (_WRITER, _WRITER, reader_scopes)
    ]
    revoked, writer, reader = (
        {"Authorization": f"Bearer {item.api_key}"} for item in issued
    )
    by_revoked_key = _queue(stack, tenant, revoked)
    by_key = _queue(stack, tenant, writer)
    assert (
        stack.client.post(tenant.runs, headers=reader, json=_body(tenant)).status_code
        == 403
    )
    accounts.revoke(
        tenant.scope.owner_id, tenant.scope.workspace_id, account.id, issued[0].key.id
    )

    calls = stack.encoder.calls
    for run in (by_editor, by_revoked_key):
        assert stack.worker.process(run)
        state = _state(database, run)
        assert (state["status"], state["error_code"], state["attempts"]) == (
            "failed",
            "access_revoked",
            1,
        )
        assert state["report_id"] is None
    assert stack.encoder.calls == calls

    # The other key of the same account still runs, and its reader can follow.
    assert stack.worker.process(by_key)
    assert (
        stack.client.get(f"{tenant.runs}/{by_key}", headers=reader).json()["status"]
        == "succeeded"
    )


def test_transient_failures_retry_then_exhaust_attempts(
    database: DisposableDatabase,
    stack: Stack,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = _tenant(database, stack, key_pair[0])
    run = _queue(stack, tenant, tenant.owner)

    def unavailable(*_: object, **__: object) -> None:
        raise RuntimeError("provider said: secret document text")

    monkeypatch.setattr(EvaluationRunner, "execute", unavailable)
    for attempt in (1, 2):
        assert stack.worker.process(run)
        state = _state(database, run)
        assert (state["status"], state["attempts"], state["delayed"]) == (
            "queued",
            attempt,
            True,
        )
        # Retries wait for their backoff, even when a message arrives early.
        published: list[UUID] = []
        stack.worker.dispatch(published.append)
        assert run not in published
        assert not stack.worker.process(run)
        _make_due(database, run)
    assert stack.worker.process(run)
    state = _state(database, run)
    assert (state["status"], state["attempts"], state["error_code"]) == (
        "failed",
        3,
        "evaluation_failed",
    )


def test_expired_leases_are_fenced(
    database: DisposableDatabase,
    stack: Stack,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    tenant = _tenant(database, stack, key_pair[0])
    stale_lease = uuid4()
    run = _queue(stack, tenant, tenant.owner)
    claim = {"run": run, "lease": stale_lease}
    with database.runtime.begin() as connection:
        claimed = connection.scalar(
            text("SELECT knowledge_engine.evaluation_run_claim(:run, :lease)"), claim
        )
    assert claimed["requested_by"] == str(tenant.scope.owner_id)
    # A running run with a live lease cannot be claimed again.
    assert not stack.worker.process(run)
    _make_due(database, run)
    assert stack.worker.process(run)
    assert _state(database, run)["attempts"] == 2
    with database.runtime.begin() as connection:
        assert (
            connection.scalar(
                text(
                    "SELECT knowledge_engine.evaluation_run_finish("
                    ":run, :lease, NULL, 'evaluation_failed', false)"
                ),
                claim,
            )
            is False
        )
    assert _state(database, run)["status"] == "succeeded"

    # A worker whose lease is taken over mid-run discards its report.
    second = UUID(
        stack.client.post(
            tenant.runs, headers=tenant.owner, json=_body(tenant, generation=True)
        ).json()["id"]
    )
    usurper = uuid4()

    def take_over() -> None:
        stack.generator.interrupt = None
        _make_due(database, second)
        with database.runtime.begin() as connection:
            connection.execute(
                text("SELECT knowledge_engine.evaluation_run_claim(:run, :lease)"),
                {"run": second, "lease": usurper},
            )

    stack.generator.interrupt = take_over
    assert not stack.worker.process(second)
    state = _state(database, second)
    assert (state["status"], state["lease"], state["report_id"]) == (
        "running",
        usurper,
        None,
    )
    with database.owner.connect() as connection:
        assert (
            connection.scalar(
                text(
                    "SELECT count(*) FROM knowledge_engine.evaluation_reports "
                    "WHERE workspace_id = :workspace"
                ),
                {"workspace": tenant.scope.workspace_id},
            )
            == 1
        )


def test_runs_cannot_be_queued_for_someone_else(
    database: DisposableDatabase,
    stack: Stack,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    tenant = _tenant(database, stack, key_pair[0])
    other = add_human(database.owner, str(uuid4()))
    insert = text(
        "INSERT INTO knowledge_engine.evaluation_runs "
        "(workspace_id, knowledge_base_id, dataset_id, dataset_version, "
        "configurations, requested_by, status) "
        "VALUES (:workspace, :kb, :dataset, 1, '[]', :requester, :status)"
    )
    params = {
        "workspace": tenant.scope.workspace_id,
        "kb": tenant.kb,
        "dataset": UUID(tenant.dataset),
    }
    for requester, status in ((other, "queued"), (tenant.scope.owner_id, "running")):
        with (
            pytest.raises(DBAPIError, match="row-level security"),
            workspace_transaction(
                database.runtime, tenant.scope.owner_id, tenant.scope.workspace_id
            ) as connection,
        ):
            connection.execute(
                insert, {**params, "requester": requester, "status": status}
            )
    # The runtime role has no direct UPDATE or DELETE on runs.
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        workspace_transaction(
            database.runtime, tenant.scope.owner_id, tenant.scope.workspace_id
        ) as connection,
    ):
        connection.execute(
            text("UPDATE knowledge_engine.evaluation_runs SET status = 'succeeded'")
        )


def test_downgrade_removes_runs(
    database: DisposableDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KE_DB_USER", "ke_migrate")
    monkeypatch.setenv("KE_DB_PASSWORD", database.migration_password.get_secret_value())
    command.downgrade(Config("alembic.ini"), "0016")
    with database.owner.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT to_regclass('knowledge_engine.evaluation_runs')")
            )
            is None
        )
        assert (
            connection.scalar(
                text(
                    "SELECT count(*) FROM pg_proc WHERE proname LIKE 'evaluation_run_%'"
                )
            )
            == 0
        )
    command.upgrade(Config("alembic.ini"), "head")
