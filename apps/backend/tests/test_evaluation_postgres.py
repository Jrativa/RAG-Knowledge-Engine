from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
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
from test_identity import AUDIENCE, ISSUER, JWKS_URL
from test_identity import key_pair as key_pair
from test_knowledge_bases_postgres import _human, _scope
from test_retrieval_postgres import _seed
from test_workspaces_postgres import add_human

from knowledge_engine.core.usage import ProviderResult, TokenUsage
from knowledge_engine.generation.service import ModelAnswer
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.knowledge_bases.models import RetrievalConfig
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.main import create_app
from knowledge_engine.retrieval.models import SearchHit
from knowledge_engine.retrieval.providers import DENSE_IDENTITY
from knowledge_engine.service_accounts.models import ServiceScope
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workspaces.repository import Workspaces, workspace_transaction

pytestmark = [pytest.mark.integration, pytest.mark.evaluation_integration]
_VECTOR = [1.0] + [0.0] * 383


class Encoder:
    identity = DENSE_IDENTITY

    def __init__(self) -> None:
        self.calls = 0

    def encode(self, query: str) -> Sequence[float]:
        self.calls += 1
        return _VECTOR


class Generator:
    model = "controlled-generator"

    def __init__(self) -> None:
        self.calls = 0
        self.interrupt: Callable[[], None] | None = None

    def answer(self, query: str, evidence: list[SearchHit]) -> ModelAnswer:
        return self.answer_with_usage(query, evidence).value

    def answer_with_usage(
        self, query: str, evidence: list[SearchHit]
    ) -> ProviderResult[ModelAnswer]:
        self.calls += 1
        if self.interrupt is not None:
            self.interrupt()
        return ProviderResult(
            ModelAnswer(
                answer="Rotate the key.", citation_ids=[evidence[0].citation.id]
            ),
            TokenUsage(12, 4),
        )


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("0010")
    disposable_database.upgrade("0011")
    with pytest.MonkeyPatch.context() as env:
        env.setenv("KE_DB_USER", "ke_migrate")
        env.setenv(
            "KE_DB_PASSWORD", disposable_database.migration_password.get_secret_value()
        )
        command.downgrade(Config("alembic.ini"), "0010")
    disposable_database.upgrade("head")
    return disposable_database


@pytest.fixture
def api(
    database: DisposableDatabase,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, Encoder, Generator]]:
    async def keys(_: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    monkeypatch.setattr(JwksCache, "_fetch_keys", keys)
    monkeypatch.setenv("KE_EVALUATION_PRICING_REVISION", "fixture-1")
    monkeypatch.setenv("KE_EVALUATION_GENERATION_INPUT_USD_PER_MILLION", "1")
    monkeypatch.setenv("KE_EVALUATION_GENERATION_OUTPUT_USD_PER_MILLION", "2")
    encoder, generator = Encoder(), Generator()
    app = create_app(
        database.settings,
        AuthSettings(issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL),
        query_encoder=encoder,
        generator=generator,
    )
    with TestClient(app) as client:
        yield client, encoder, generator


def _dataset(document: UUID) -> dict[str, object]:
    return {
        "document_ids": [str(document)],
        "cases": [
            {
                "id": "rotate",
                "query": "rotate key",
                "relevance": {str(document): 3},
                "reference_answer": "Rotate the key.",
                "expected_abstention": False,
            }
        ],
    }


def test_evaluation_api_compare_persist_export_and_enforce_boundaries(
    database: DisposableDatabase,
    api: tuple[TestClient, Encoder, Generator],
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    client, encoder, generator = api
    scope, foreign = _scope(database), _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    outsider = _human(key_pair[0], foreign.owner_subject)
    kb = KnowledgeBases(database.runtime).create(
        scope.owner_id,
        scope.workspace_id,
        "Evaluated",
        None,
        INDEXING,
        RetrievalConfig(5),
    )
    other_kb = KnowledgeBases(database.runtime).create(
        foreign.owner_id,
        foreign.workspace_id,
        "Foreign evaluated",
        None,
        INDEXING,
        RetrievalConfig(5),
    )
    doc = _seed(
        database, scope.workspace_id, kb.id, "rotate key private chunk", _VECTOR
    )
    other_doc = _seed(
        database, foreign.workspace_id, other_kb.id, "foreign chunk", _VECTOR
    )
    base = f"{scope.url}/{kb.id}"
    datasets = f"{base}/evaluation-datasets"
    runs = f"{base}/evaluations"
    assert (
        client.post(
            datasets, headers=owner, json={"name": "Foreign", **_dataset(other_doc)}
        ).status_code
        == 404
    )
    created = client.post(datasets, headers=owner, json={"name": "QA", **_dataset(doc)})
    assert created.status_code == 201, created.text
    dataset = created.json()
    dataset_id = dataset["dataset_id"]
    assert client.get(datasets, headers=owner).json()[0]["latest_version"] == 1
    versions = f"{datasets}/{dataset_id}/versions"
    assert client.get(f"{versions}/1", headers=owner).json() == dataset
    assert client.get(f"{versions}/1", headers=outsider).status_code == 404

    viewer_subject = str(uuid4())
    viewer_id = add_human(database.owner, viewer_subject)
    workspaces = Workspaces(database.runtime)
    workspaces.add_member(scope.owner_id, scope.workspace_id, viewer_id, "viewer")
    viewer = _human(key_pair[0], viewer_subject)
    body = {
        "dataset_id": dataset_id,
        "dataset_version": 1,
        "configurations": [
            {"name": "dense", "kind": "retrieval", "strategy": "dense", "top_k": 1},
            {"name": "hybrid", "kind": "retrieval", "strategy": "hybrid", "top_k": 1},
        ],
    }
    assert client.post(runs, headers=viewer, json=body).status_code == 403
    assert client.post(runs, headers=outsider, json=body).status_code == 404
    response = client.post(runs, headers=owner, json=body)
    assert response.status_code == 201, response.text
    stored = response.json()
    assert encoder.calls == 2 and generator.calls == 0
    for item in stored["report"]["experiments"]:
        assert item["retrieval_metrics"]["recall_at_k"] == {"mean": 1.0, "count": 1}
        assert item["generation_metrics"] is None
    assert (
        "private chunk" not in response.text and "reference_answer" not in response.text
    )
    assert client.get(runs, headers=viewer).json()[0]["id"] == stored["id"]
    report_url = f"{runs}/{stored['id']}"
    assert client.get(report_url, headers=viewer).json() == stored
    export = client.get(f"{report_url}/export", headers=viewer)
    assert (
        export.json() == stored
        and "attachment;" in export.headers["content-disposition"]
    )
    assert client.get(f"{report_url}/export", headers=outsider).status_code == 404
    account = ServiceAccounts(database.runtime).create(
        scope.owner_id, scope.workspace_id, "service", None, ["workspace:read"]
    )
    key = ServiceAccounts(database.runtime).issue(
        scope.owner_id,
        scope.workspace_id,
        account.id,
        ["workspace:read"],
        1,
    )
    assert (
        client.get(runs, headers={"Authorization": f"Bearer {key.api_key}"}).status_code
        == 403
    )

    context = client.post(
        runs,
        headers=owner,
        json={
            **body,
            "configurations": [{"name": "context", "kind": "long_context"}],
        },
    )
    assert context.status_code == 201, context.text
    assert encoder.calls == 2 and generator.calls == 1
    comparison = context.json()["report"]["experiments"][0]
    assert comparison["retrieval_metrics"] is None
    assert comparison["generation_metrics"]["normalized_exact_match"] == {
        "mean": 1.0,
        "count": 1,
    }
    assert comparison["usage"]["generation"]["estimated_usd"] == "0.00002"

    def publish(_: int) -> int:
        response = client.post(
            versions,
            headers=owner,
            json={
                "expected_version": 1,
                **_dataset(doc),
            },
        )
        return int(response.status_code)

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(publish, range(2))) == [201, 409]
    assert client.get(f"{versions}/1", headers=owner).json() == dataset
    with workspace_transaction(
        database.runtime, foreign.owner_id, foreign.workspace_id
    ) as conn:
        assert (
            conn.scalar(
                text("SELECT count(*) FROM knowledge_engine.evaluation_reports")
            )
            == 0
        )
    with database.runtime.begin() as conn, pytest.raises(DBAPIError):
        conn.execute(
            text("UPDATE knowledge_engine.evaluation_reports SET report = '{}'::jsonb")
        )
    with database.owner.begin() as conn:
        conn.execute(
            text(
                "UPDATE knowledge_engine.documents "
                "SET current_generation = NULL WHERE id = :id"
            ),
            {"id": doc},
        )
    assert client.post(runs, headers=owner, json=body).status_code == 409
    assert client.get(report_url, headers=owner).json() == stored


def test_evaluation_checks_corpus_again_after_provider_call(
    database: DisposableDatabase,
    api: tuple[TestClient, Encoder, Generator],
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    client, _, generator = api
    scope = _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    response = client.post(
        scope.url,
        headers=owner,
        json={
            "name": "Generation",
            "indexing_config": asdict(INDEXING),
        },
    )
    assert response.status_code == 201
    kb = UUID(response.json()["id"])
    doc = _seed(database, scope.workspace_id, kb, "rotate key", _VECTOR)
    base = f"{scope.url}/{kb}"
    response = client.post(
        f"{base}/evaluation-datasets",
        headers=owner,
        json={"name": "QA", **_dataset(doc)},
    )
    assert response.status_code == 201

    def remove_current_generation() -> None:
        with database.owner.begin() as conn:
            conn.execute(
                text(
                    "UPDATE knowledge_engine.documents "
                    "SET current_generation = NULL WHERE id = :id"
                ),
                {"id": doc},
            )

    generator.interrupt = remove_current_generation
    runs = f"{base}/evaluations"
    response = client.post(
        runs,
        headers=owner,
        json={
            "dataset_id": response.json()["dataset_id"],
            "dataset_version": 1,
            "configurations": [{"name": "generation", "kind": "generation"}],
        },
    )
    assert response.status_code == 409
    assert generator.calls == 1
    assert client.get(runs, headers=owner).json() == []


def test_provider_failure_and_revocation_are_distinct(
    database: DisposableDatabase,
    api: tuple[TestClient, Encoder, Generator],
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    client, _, generator = api
    scope = _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    subject = str(uuid4())
    member = add_human(database.owner, subject)
    headers = _human(key_pair[0], subject)
    workspaces = Workspaces(database.runtime)
    workspaces.add_member(scope.owner_id, scope.workspace_id, member, "editor")
    kb = KnowledgeBases(database.runtime).create(
        scope.owner_id,
        scope.workspace_id,
        "Evaluation failures",
        None,
        INDEXING,
        RetrievalConfig(5),
    )
    doc = _seed(database, scope.workspace_id, kb.id, "rotate key", _VECTOR)
    base = f"{scope.url}/{kb.id}"
    authored = client.post(
        f"{base}/evaluation-datasets",
        headers=headers,
        json={"name": "QA", **_dataset(doc)},
    )
    assert authored.status_code == 201, authored.text
    runs = f"{base}/evaluations"
    body = {
        "dataset_id": authored.json()["dataset_id"],
        "dataset_version": 1,
        "configurations": [{"name": "generation", "kind": "generation"}],
    }

    def provider_failure() -> None:
        raise RuntimeError("private provider diagnostic")

    generator.interrupt = provider_failure
    failed = client.post(runs, headers=headers, json=body)
    assert failed.status_code == 201
    assert "private provider diagnostic" not in failed.text
    comparison = failed.json()["report"]["experiments"][0]
    assert comparison["failed_cases"] == 1 and comparison["successful_cases"] == 0
    assert comparison["cases"][0]["error"] == "generation_unavailable"
    assert comparison["generation_metrics"]["normalized_exact_match"] == {
        "mean": None,
        "count": 0,
    }
    assert comparison["usage"]["generation"]["estimated_usd"] is None
    assert comparison["retrieval_metrics"]["recall_at_k"] == {"mean": 1.0, "count": 1}

    generator.interrupt = None
    success = client.post(runs, headers=headers, json=body)
    assert success.status_code == 201
    assert success.json()["report"]["experiments"][0]["successful_cases"] == 1

    def revoke() -> None:
        workspaces.remove_member(scope.owner_id, scope.workspace_id, member)

    generator.interrupt = revoke
    assert client.post(runs, headers=headers, json=body).status_code == 404
    assert len(client.get(runs, headers=owner).json()) == 2
    assert client.get(runs, headers=headers).status_code == 404


def test_scoped_service_keys_publish_run_and_read_evaluations(
    database: DisposableDatabase,
    api: tuple[TestClient, Encoder, Generator],
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    client, encoder, generator = api
    scope, foreign = _scope(database), _scope(database)
    bases = KnowledgeBases(database.runtime)
    kb = bases.create(
        scope.owner_id,
        scope.workspace_id,
        "Service evaluated",
        None,
        INDEXING,
        RetrievalConfig(5),
    )
    foreign_kb = bases.create(
        foreign.owner_id,
        foreign.workspace_id,
        "Foreign",
        None,
        INDEXING,
        RetrievalConfig(5),
    )
    doc = _seed(database, scope.workspace_id, kb.id, "rotate key service", _VECTOR)
    base = f"{scope.url}/{kb.id}"
    datasets, runs = f"{base}/evaluation-datasets", f"{base}/evaluations"

    accounts = ServiceAccounts(database.runtime)
    writer_scopes: list[ServiceScope] = [
        "knowledge_bases:read",
        "retrieval:query",
        "evaluations:read",
        "evaluations:write",
    ]
    account = accounts.create(
        scope.owner_id, scope.workspace_id, "CI", None, writer_scopes
    )

    def key(granted: list[ServiceScope]) -> tuple[UUID, dict[str, str]]:
        issued = accounts.issue(
            scope.owner_id, scope.workspace_id, account.id, granted, 1
        )
        return issued.key.id, {"Authorization": f"Bearer {issued.api_key}"}

    writer_id, writer = key(writer_scopes)
    _, reader = key(["knowledge_bases:read", "evaluations:read"])
    _, no_search = key(
        ["knowledge_bases:read", "evaluations:read", "evaluations:write"]
    )

    payload = {"name": "CI", **_dataset(doc)}
    created = client.post(datasets, headers=writer, json=payload)
    assert created.status_code == 201, created.text
    dataset_id = created.json()["dataset_id"]
    versions = f"{datasets}/{dataset_id}/versions"

    def publish(_: int) -> int:
        response = client.post(
            versions, headers=writer, json={"expected_version": 1, **_dataset(doc)}
        )
        return int(response.status_code)

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(publish, range(2))) == [201, 409]

    body = {
        "dataset_id": dataset_id,
        "dataset_version": 2,
        "configurations": [
            {"name": "dense", "kind": "retrieval", "strategy": "dense", "top_k": 1},
            {"name": "context", "kind": "long_context"},
        ],
    }
    encoder_calls, generator_calls = encoder.calls, generator.calls
    for headers in (reader, no_search):
        assert client.post(runs, headers=headers, json=body).status_code == 403
    assert (encoder.calls, generator.calls) == (encoder_calls, generator_calls)
    assert (
        client.post(
            datasets, headers=reader, json={"name": "x", **_dataset(doc)}
        ).status_code
        == 403
    )

    ran = client.post(runs, headers=writer, json=body)
    assert ran.status_code == 201, ran.text
    report_id = ran.json()["id"]
    assert encoder.calls == encoder_calls + 1
    assert generator.calls == generator_calls + 1
    for headers in (writer, reader):
        assert [item["id"] for item in client.get(runs, headers=headers).json()] == [
            report_id
        ]
        assert client.get(f"{runs}/{report_id}", headers=headers).status_code == 200
        assert client.get(f"{versions}/2", headers=headers).status_code == 200
        assert client.get(datasets, headers=headers).json()[0]["latest_version"] == 2

    foreign_base = f"{foreign.url}/{foreign_kb.id}"
    assert client.get(f"{foreign_base}/evaluations", headers=writer).status_code == 404
    assert (
        client.get(
            f"{scope.url}/{foreign_kb.id}/evaluations", headers=writer
        ).status_code
        == 404
    )

    accounts.revoke(scope.owner_id, scope.workspace_id, account.id, writer_id)
    assert client.post(runs, headers=writer, json=body).status_code == 401
