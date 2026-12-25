import importlib
import os
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from time import monotonic, sleep
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from celery.contrib.testing.worker import start_worker  # type: ignore[import-untyped]
from conftest import DisposableDatabase
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi.testclient import TestClient
from jwt import PyJWK
from knowledge_engine_client import (
    ConflictError,
    KnowledgeEngine,
    NotFoundError,
    PermissionDeniedError,
)
from pydantic import SecretStr
from sqlalchemy import text
from test_document_processing import INDEXING, FakeModel
from test_identity import AUDIENCE, ISSUER, JWKS_URL
from test_identity import key_pair as key_pair
from test_knowledge_bases_postgres import _human, _scope
from test_workspaces_postgres import add_human

from knowledge_engine.core.database import create_database_engine
from knowledge_engine.documents.storage import (
    S3Storage,
    StorageError,
    StorageSettings,
    source_key,
)
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.main import create_app
from knowledge_engine.retrieval.models import ModelIdentity
from knowledge_engine.service_accounts.models import ServiceScope
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workers.ingestion import IngestionWorker
from knowledge_engine.workspaces.repository import Workspaces, workspace_transaction

pytestmark = [pytest.mark.integration, pytest.mark.ingestion_integration]


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("0007")
    _scope(disposable_database)
    disposable_database.upgrade("head")
    return disposable_database


@pytest.fixture(scope="module")
def worker(database: DisposableDatabase) -> Iterator[IngestionWorker]:
    settings = database.settings.model_copy(
        update={
            "user": "ke_ingestion_worker",
            "password": SecretStr(os.environ["KE_INGESTION_WORKER_PASSWORD"]),
        }
    )
    engine = create_database_engine(settings, statement_timeout_ms=30_000)
    try:
        yield IngestionWorker(engine, S3Storage(StorageSettings()), FakeModel)
    finally:
        engine.dispose()


@pytest.fixture
def api(
    database: DisposableDatabase,
    worker: IngestionWorker,
    monkeypatch: pytest.MonkeyPatch,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> Iterator[TestClient]:
    async def fetch_keys(_cache: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    monkeypatch.setattr(JwksCache, "_fetch_keys", fetch_keys)
    auth = AuthSettings(issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL)
    with TestClient(create_app(database.settings, auth, worker.storage)) as client:
        yield client


def _upload(
    api: TestClient, base: str, token: dict[str, str], key: str, data: bytes
) -> Any:
    return api.post(
        f"{base}/documents",
        headers={**token, "Idempotency-Key": key},
        files={"file": ("guide.txt", data, "text/plain")},
    )


def _wait_for_job(api: TestClient, url: str, token: dict[str, str]) -> dict[str, Any]:
    deadline = monotonic() + 20
    while monotonic() < deadline:
        result: dict[str, Any] = api.get(url, headers=token).json()
        if result.get("status") in {"succeeded", "failed"}:
            return result
        sleep(0.2)
    pytest.fail("Queued ingestion did not reach a terminal state")


def test_real_storage_queue_and_workspace_boundaries(
    database: DisposableDatabase,
    worker: IngestionWorker,
    api: TestClient,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = _scope(database)
    foreign = _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    foreign_token = _human(key_pair[0], foreign.owner_subject)
    viewer_subject = str(uuid4())
    viewer_id = add_human(database.owner, viewer_subject)
    Workspaces(database.runtime).add_member(
        scope.owner_id, scope.workspace_id, viewer_id, "viewer"
    )
    viewer = _human(key_pair[0], viewer_subject)
    create = api.post(
        scope.url,
        headers=owner,
        json={"name": "Ingestion", "indexing_config": asdict(INDEXING)},
    )
    assert create.status_code == 201, create.text
    kb = UUID(create.json()["id"])
    base = f"{scope.url}/{kb}"
    assert _upload(api, base, viewer, "viewer", b"test").status_code == 403
    assert _upload(api, base, foreign_token, "foreign", b"test").status_code == 404

    with ThreadPoolExecutor(max_workers=2) as executor:
        uploads = list(
            executor.map(
                lambda _: _upload(api, base, owner, "opaque", b"abcdefghijkl"), range(2)
            )
        )
    assert [response.status_code for response in uploads] == [202, 202], [
        response.text for response in uploads
    ]
    accepted = uploads[0].json()
    assert accepted == uploads[1].json()
    assert _upload(api, base, owner, "opaque", b"different").status_code == 409
    assert _upload(api, base, owner, "duplicate", b"abcdefghijkl").status_code == 409
    document = UUID(accepted["document_id"])
    job_id = UUID(accepted["job_id"])
    object_key = source_key(scope.workspace_id, kb, document)
    assert worker.storage.get(object_key) == b"abcdefghijkl"
    detail = f"{base}/documents/{document}"
    job_url = f"{base}/jobs/{job_id}"
    assert api.get(detail, headers=viewer).status_code == 200
    assert api.get(detail, headers=foreign_token).status_code == 404
    assert api.get(job_url, headers=foreign_token).status_code == 404
    assert (
        api.get(f"{foreign.url}/{kb}/documents", headers=foreign_token).status_code
        == 404
    )
    assert api.delete(detail, headers=viewer).status_code == 403

    celery_app = importlib.import_module("knowledge_engine.workers.celery_app")
    monkeypatch.setattr(celery_app, "worker", lambda: worker)
    with start_worker(celery_app.app, perform_ping_check=False):
        celery_app.dispatch_ingestion()
        assert _wait_for_job(api, job_url, owner)["status"] == "succeeded"

    assert api.get(detail, headers=owner).json()["current_generation"] == str(job_id)
    with database.owner.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT embedding_dimensions, ordinal "
                "FROM knowledge_engine.document_chunks "
                "WHERE document_id = :document ORDER BY ordinal"
            ),
            {"document": document},
        ).all()
        assert [tuple(row) for row in rows] == [(384, 0), (384, 1), (384, 2), (384, 3)]

    published = api.put(
        f"{base}/indexing-config",
        headers=owner,
        json={**asdict(INDEXING), "expected_version": 1, "chunk_size": 5},
    )
    assert published.status_code == 200
    reindex_headers = {**owner, "Idempotency-Key": "reindex"}
    new = api.post(f"{detail}/reindex", headers=reindex_headers)
    assert new.status_code == 202, new.text
    assert api.post(f"{detail}/reindex", headers=reindex_headers).json() == new.json()
    replacement = UUID(new.json()["job_id"])
    assert api.get(detail, headers=owner).json()["current_generation"] == str(job_id)
    assert worker.process(replacement)
    assert api.get(detail, headers=owner).json()["current_generation"] == str(
        replacement
    )

    interrupted = api.post(
        f"{detail}/reindex", headers={**owner, "Idempotency-Key": "interrupted"}
    )
    assert interrupted.status_code == 202
    expired_job = UUID(interrupted.json()["job_id"])
    expired_lease = uuid4()
    lease = {"job": expired_job, "lease": expired_lease}
    with worker.engine.begin() as connection:
        assert (
            connection.scalar(
                text("SELECT knowledge_engine.ingestion_claim(:job, :lease)"), lease
            )
            is not None
        )
    assert not worker.process(expired_job)
    with database.owner.begin() as connection:
        connection.execute(
            text(
                "UPDATE knowledge_engine.ingestion_jobs "
                "SET lease_until = statement_timestamp() - interval '1 second' "
                "WHERE id = :job"
            ),
            lease,
        )
    assert worker.process(expired_job)
    with worker.engine.begin() as connection:
        assert (
            connection.scalar(
                text(
                    "SELECT knowledge_engine.ingestion_finish("
                    ":job, :lease, NULL, 'processing_failed', false)"
                ),
                lease,
            )
            is False
        )
    final_job = api.get(f"{base}/jobs/{expired_job}", headers=owner)
    assert final_job.json()["status"] == "succeeded"
    assert final_job.json()["attempts"] == 2
    assert api.get(detail, headers=owner).json()["current_generation"] == str(
        expired_job
    )

    assert api.delete(base, headers=owner).status_code == 409
    assert api.delete(detail, headers=owner).status_code == 204
    assert api.get(detail, headers=owner).status_code == 404
    assert api.get(job_url, headers=owner).status_code == 404
    jobs: list[UUID] = []
    worker.dispatch(jobs.append)
    assert len(jobs) == 1
    assert worker.process(jobs[0])
    assert not worker.process(jobs[0])
    with pytest.raises(StorageError):
        worker.storage.get(object_key)
    assert api.delete(base, headers=owner).status_code == 204


def test_runtime_and_worker_acl(
    database: DisposableDatabase, worker: IngestionWorker
) -> None:
    with database.runtime.connect() as conn:
        assert (
            conn.scalar(text("SELECT count(id) FROM knowledge_engine.documents")) == 0
        )
        assert (
            conn.scalar(text("SELECT count(id) FROM knowledge_engine.ingestion_jobs"))
            == 0
        )
        assert (
            conn.scalar(
                text(
                    "SELECT has_function_privilege(current_user, "
                    "'knowledge_engine.ingestion_claim(uuid,uuid)', 'EXECUTE')"
                )
            )
            is False
        )
    with worker.engine.connect() as conn:
        assert conn.execute(
            text(
                "SELECT rolsuper, rolbypassrls, rolcreaterole FROM pg_roles "
                "WHERE rolname = current_user"
            )
        ).one() == (False, False, False)
        assert (
            conn.scalar(
                text(
                    "SELECT has_table_privilege(current_user, "
                    "'knowledge_engine.documents', 'SELECT')"
                )
            )
            is False
        )
        assert (
            conn.scalar(
                text(
                    "SELECT has_function_privilege(current_user, "
                    "'knowledge_engine.ingestion_reserve"
                    "(uuid,uuid,uuid,text,text,text,bigint,integer,text)',"
                    "'EXECUTE')"
                )
            )
            is False
        )
    scope = _scope(database)
    with workspace_transaction(
        database.runtime, scope.owner_id, scope.workspace_id
    ) as conn:
        assert (
            conn.scalar(text("SELECT count(id) FROM knowledge_engine.documents")) == 0
        )


def test_scoped_service_keys_ingest_and_read_documents(
    database: DisposableDatabase,
    worker: IngestionWorker,
    api: TestClient,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    scope, foreign = _scope(database), _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    other = _human(key_pair[0], foreign.owner_subject)
    settings = {"name": "Service ingestion", "indexing_config": asdict(INDEXING)}
    kb = UUID(api.post(scope.url, headers=owner, json=settings).json()["id"])
    foreign_kb = UUID(api.post(foreign.url, headers=other, json=settings).json()["id"])
    base = f"{scope.url}/{kb}"

    accounts = ServiceAccounts(database.runtime)
    ceiling: list[ServiceScope] = [
        "knowledge_bases:read",
        "documents:read",
        "documents:write",
    ]
    account = accounts.create(
        scope.owner_id, scope.workspace_id, "Ingest", None, ceiling
    )

    def key(granted: list[ServiceScope]) -> tuple[UUID, dict[str, str]]:
        issued = accounts.issue(
            scope.owner_id, scope.workspace_id, account.id, granted, 1
        )
        return issued.key.id, {"Authorization": f"Bearer {issued.api_key}"}

    writer_id, writer = key(ceiling)
    _, reader = key(["knowledge_bases:read", "documents:read"])
    _, catalog = key(["knowledge_bases:read"])

    accepted = _upload(api, base, writer, "service", b"service source text")
    assert accepted.status_code == 202, accepted.text
    replay = _upload(api, base, writer, "service", b"service source text")
    assert replay.json() == accepted.json()
    document = accepted.json()["document_id"]
    job_id = UUID(accepted.json()["job_id"])
    assert worker.process(job_id)

    detail = f"{base}/documents/{document}"
    for headers in (writer, reader):
        assert api.get(detail, headers=headers).status_code == 200
        listed = api.get(f"{base}/documents", headers=headers).json()["items"]
        assert [item["id"] for item in listed] == [document]
        job = api.get(f"{base}/jobs/{job_id}", headers=headers)
        assert job.json()["status"] == "succeeded"

    # Without the document scopes a key can neither read nor write sources.
    assert api.get(detail, headers=catalog).status_code == 403
    assert api.get(f"{base}/documents", headers=catalog).status_code == 403
    assert _upload(api, base, reader, "reader", b"denied").status_code == 403
    assert _upload(api, base, catalog, "catalog", b"denied").status_code == 403
    denied = api.post(f"{detail}/reindex", headers={**reader, "Idempotency-Key": "r"})
    assert denied.status_code == 403
    assert api.delete(detail, headers=reader).status_code == 403

    # Keys cannot reach another tenant's knowledge base.
    foreign_base = f"{foreign.url}/{foreign_kb}"
    assert _upload(api, foreign_base, writer, "foreign", b"x").status_code == 404
    assert api.get(f"{foreign_base}/documents", headers=writer).status_code == 404
    other_kb = _upload(api, f"{scope.url}/{foreign_kb}", writer, "kb", b"x")
    assert other_kb.status_code == 404

    reindexed = api.post(
        f"{detail}/reindex", headers={**writer, "Idempotency-Key": "service-reindex"}
    )
    assert reindexed.status_code == 202, reindexed.text
    assert worker.process(UUID(reindexed.json()["job_id"]))

    # A revoked key loses write access immediately.
    accounts.revoke(scope.owner_id, scope.workspace_id, account.id, writer_id)
    assert _upload(api, base, writer, "revoked", b"denied").status_code == 401
    assert api.delete(detail, headers=writer).status_code == 401

    assert api.delete(detail, headers=owner).status_code == 204
    jobs: list[UUID] = []
    worker.dispatch(jobs.append)
    for queued in jobs:
        worker.process(queued)
    assert api.delete(base, headers=owner).status_code == 204


class _HostedEmbedder:
    """A deterministic stand-in for a remote embedding endpoint."""

    identity = ModelIdentity("hosted-embedder", "2026-01", 4)
    max_input_tokens = 200

    def __init__(self) -> None:
        self.inputs: list[str] = []

    def embed(self, texts: list[str]) -> Sequence[Sequence[float]]:
        self.inputs.extend(texts)
        return [
            [
                float("kestrel" in text.lower()),
                float("eagle" in text.lower()),
                float("owl" in text.lower()),
                0.1,
            ]
            for text in texts
        ]


def test_remote_character_profile_indexes_and_retrieves(
    database: DisposableDatabase,
    worker: IngestionWorker,
    monkeypatch: pytest.MonkeyPatch,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    async def fetch_keys(_cache: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    monkeypatch.setattr(JwksCache, "_fetch_keys", fetch_keys)
    hosted = _HostedEmbedder()
    remote_worker = IngestionWorker(
        worker.engine, worker.storage, FakeModel, remote=hosted
    )
    auth = AuthSettings(issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL)
    app = create_app(database.settings, auth, worker.storage, remote_embedder=hosted)
    scope = _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    profile = {
        "embedding_model_id": "hosted-embedder",
        "embedding_model_revision": "2026-01",
        "embedding_dimensions": 4,
        "chunk_size": 120,
        "chunk_overlap": 20,
        "chunk_unit": "characters",
    }
    source = (
        b"The eagle hunts over open country and soars on thermals.\n\n"
        b"A kestrel hovers in place before it drops onto small prey. "
        b"Kestrels often hunt along roadsides.\n\n"
        b"The owl hunts at night and relies on hearing."
    )
    with TestClient(app) as client:
        created = client.post(
            scope.url,
            headers=owner,
            json={"name": "Hosted", "indexing_config": profile},
        )
        assert created.status_code == 201, created.text
        base = f"{scope.url}/{created.json()['id']}"
        config = client.get(f"{base}/indexing-config", headers=owner).json()
        assert config["config"]["chunk_unit"] == "characters"

        accepted = _upload(client, base, owner, "hosted", source)
        assert accepted.status_code == 202, accepted.text
        assert remote_worker.process(UUID(accepted.json()["job_id"]))
        assert hosted.inputs and all(len(text) <= 120 for text in hosted.inputs)
        assert any(text.startswith("A kestrel") for text in hosted.inputs)

        found = client.post(
            f"{base}/retrieve",
            headers=owner,
            json={"query": "Where does a kestrel hunt?", "top_k": 1},
        )
        assert found.status_code == 200, found.text
        hit = found.json()["hits"][0]
        assert "kestrel" in hit["content"].lower()
        assert found.json()["embedding_model"]["id"] == "hosted-embedder"

        # A remote model has no tokenizer, so token profiles are not executable.
        published = client.put(
            f"{base}/indexing-config",
            headers=owner,
            json={**profile, "chunk_unit": "tokens", "expected_version": 1},
        )
        assert published.status_code == 200
        assert _upload(client, base, owner, "tokens", b"owl").status_code == 422
        retrieval = client.post(
            f"{base}/retrieve", headers=owner, json={"query": "owl"}
        )
        assert retrieval.status_code == 200


class _InProcess(httpx.BaseTransport):
    """Route client requests to the in-process app, leaving it open on close."""

    def __init__(self, api: TestClient) -> None:
        self.api = api

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        transport: httpx.BaseTransport = self.api._transport
        return transport.handle_request(request)


def test_python_client_ingests_and_retrieves_with_a_service_key(
    database: DisposableDatabase,
    worker: IngestionWorker,
    api: TestClient,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    scope, foreign = _scope(database), _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    other = _human(key_pair[0], foreign.owner_subject)
    indexing = replace(
        INDEXING, chunk_size=200, chunk_overlap=0, chunk_unit="characters"
    )
    settings = {"name": "Client", "indexing_config": asdict(indexing)}
    kb = api.post(scope.url, headers=owner, json=settings).json()["id"]
    foreign_kb = api.post(foreign.url, headers=other, json=settings).json()["id"]

    accounts = ServiceAccounts(database.runtime)
    scopes: list[ServiceScope] = [
        "knowledge_bases:read",
        "retrieval:query",
        "documents:read",
        "documents:write",
    ]
    account = accounts.create(scope.owner_id, scope.workspace_id, "SDK", None, scopes)

    def engine(granted: list[ServiceScope]) -> KnowledgeEngine:
        issued = accounts.issue(
            scope.owner_id, scope.workspace_id, account.id, granted, 1
        )
        return KnowledgeEngine(
            "https://testserver", issued.api_key, transport=_InProcess(api)
        )

    with engine(scopes) as client, engine(["knowledge_bases:read"]) as catalog:
        profile = client.me()
        assert "workspace_id" in profile
        assert profile["workspace_id"] == str(scope.workspace_id)
        assert [
            base["id"] for base in client.iter_knowledge_bases(scope.workspace_id)
        ] == [kb]

        queued = client.upload_document(
            scope.workspace_id,
            kb,
            "falcons.txt",
            b"Peregrine falcons dive faster than any other bird.",
            idempotency_key="sdk-upload",
        )
        assert worker.process(UUID(queued["job_id"]))
        job = client.wait_for_job(scope.workspace_id, kb, queued["job_id"])
        assert job["status"] == "succeeded"
        document = client.get_document(scope.workspace_id, kb, queued["document_id"])
        assert document["state"] == "ready"

        found = client.retrieve(
            scope.workspace_id, kb, "peregrine falcons", strategy="lexical"
        )
        assert found["hits"][0]["citation"]["document_id"] == queued["document_id"]

        with pytest.raises(ConflictError):
            client.upload_document(
                scope.workspace_id,
                kb,
                "falcons.txt",
                b"Different bytes",
                idempotency_key="sdk-upload",
            )
        with pytest.raises(PermissionDeniedError):
            catalog.upload_document(scope.workspace_id, kb, "x.txt", b"text")
        with pytest.raises(NotFoundError):
            client.list_documents(foreign.workspace_id, foreign_kb)
