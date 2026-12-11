import json
from collections.abc import Iterator, Sequence
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from conftest import DisposableDatabase
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi.testclient import TestClient
from jwt import PyJWK
from sqlalchemy import text
from test_document_processing import INDEXING
from test_identity import AUDIENCE, ISSUER, JWKS_URL
from test_identity import key_pair as key_pair
from test_knowledge_bases_postgres import _human, _scope
from test_workspaces_postgres import add_human

from knowledge_engine.generation.service import ModelAnswer
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.main import create_app
from knowledge_engine.retrieval.models import ModelIdentity, SearchHit
from knowledge_engine.retrieval.providers import DENSE_IDENTITY
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workspaces.repository import Workspaces

pytestmark = [pytest.mark.integration, pytest.mark.retrieval_integration]


class Encoder:
    identity = DENSE_IDENTITY

    def encode(self, query: str) -> Sequence[float]:
        return [1.0] + [0.0] * 383


class Scorer:
    identity = ModelIdentity("test-reranker", "test-revision")

    def __init__(self) -> None:
        self.candidates: list[str] = []
        self.invalid = False

    def score(self, query: str, passages: list[str]) -> Sequence[float]:
        self.candidates = passages
        if self.invalid:
            return [float("nan")] * len(passages)
        return [float(i) for i in range(len(passages))]


class Generator:
    model = "test-generator"

    def __init__(self) -> None:
        self.calls = 0
        self.invent_citation = False

    def answer(self, query: str, evidence: list[SearchHit]) -> ModelAnswer:
        self.calls += 1
        return ModelAnswer(
            answer="A grounded test answer.",
            citation_ids=[
                "invented" if self.invent_citation else evidence[0].citation.id
            ],
        )


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("0008")
    scope = _scope(disposable_database)
    with disposable_database.owner.begin() as connection:
        kb = connection.scalar(
            text(
                "INSERT INTO knowledge_engine.knowledge_bases (workspace_id, name) "
                "VALUES (:workspace, 'Existing') RETURNING id"
            ),
            {"workspace": scope.workspace_id},
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_engine.knowledge_base_indexing_profiles "
                "(workspace_id, knowledge_base_id, version, embedding_model_id,"
                " embedding_model_revision, embedding_dimensions, "
                "chunk_size, chunk_overlap) "
                "VALUES (:workspace, :kb, 1, 'existing', 'v1', 384, 128, 16)"
            ),
            {"workspace": scope.workspace_id, "kb": kb},
        )
    disposable_database.upgrade("head")
    with disposable_database.owner.connect() as connection:
        assert (
            connection.scalar(
                text(
                    "SELECT ranking_mode FROM knowledge_engine.knowledge_bases "
                    "WHERE id = :kb"
                ),
                {"kb": kb},
            )
            == "dense"
        )
    return disposable_database


@pytest.fixture
def api(
    database: DisposableDatabase,
    monkeypatch: pytest.MonkeyPatch,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> Iterator[tuple[TestClient, Scorer, Generator]]:
    async def fetch_keys(_cache: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    monkeypatch.setattr(JwksCache, "_fetch_keys", fetch_keys)
    auth = AuthSettings(issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL)
    scorer, generator = Scorer(), Generator()
    app = create_app(
        database.settings,
        auth,
        query_encoder=Encoder(),
        reranker=scorer,
        generator=generator,
    )
    with TestClient(app) as client:
        yield client, scorer, generator


def _seed(
    database: DisposableDatabase,
    workspace: UUID,
    kb: UUID,
    content: str,
    vector: list[float],
    *,
    visible: bool = True,
) -> UUID:
    document, job = uuid4(), uuid4()
    params = {
        "workspace": workspace,
        "kb": kb,
        "doc": document,
        "job": job,
        "content": content,
        "embedding": json.dumps(vector),
        "key": str(document),
        "visible": visible,
    }
    with database.owner.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO knowledge_engine.documents "
                "(id, workspace_id, knowledge_base_id, filename, content_type, "
                "content_sha256, byte_size, upload_key, "
                "upload_version, state, deleted_at) "
                "VALUES (:doc, :workspace, :kb, 'fixture.txt', 'text/plain', "
                "encode(sha256(convert_to(:key, 'UTF8')), 'hex'), "
                "10, :key, 1, 'ready', "
                "CASE WHEN :visible THEN NULL ELSE statement_timestamp() END)"
            ),
            params,
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_engine.ingestion_jobs "
                "(id, workspace_id, knowledge_base_id, document_id, indexing_version, "
                "kind, status) VALUES (:job, :workspace, :kb, :doc, 1, "
                "'index', 'succeeded')"
            ),
            params,
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_engine.document_chunks "
                "(workspace_id, knowledge_base_id, document_id, generation_id, "
                "indexing_version, ordinal, content, embedding_dimensions, embedding) "
                "VALUES (:workspace, :kb, :doc, :job, 1, 0, :content, 384, "
                "CAST(:embedding AS public.vector))"
            ),
            params,
        )
        connection.execute(
            text(
                "UPDATE knowledge_engine.documents SET current_generation = :job "
                "WHERE id = :doc"
            ),
            params,
        )
    return document


def test_dense_reranked_and_generation_share_the_scoped_citations(
    database: DisposableDatabase,
    api: tuple[TestClient, Scorer, Generator],
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    client, scorer, generator = api
    tenant, foreign = _scope(database), _scope(database)
    owner = _human(key_pair[0], tenant.owner_subject)
    other = _human(key_pair[0], foreign.owner_subject)
    viewer_subject = str(uuid4())
    viewer_id = add_human(database.owner, viewer_subject)
    Workspaces(database.runtime).add_member(
        tenant.owner_id, tenant.workspace_id, viewer_id, "viewer"
    )
    viewer = _human(key_pair[0], viewer_subject)
    settings = {"name": "Searchable", "indexing_config": asdict(INDEXING)}
    kb = UUID(client.post(tenant.url, json=settings, headers=owner).json()["id"])
    foreign_kb = UUID(
        client.post(foreign.url, json=settings, headers=other).json()["id"]
    )
    url = f"{tenant.url}/{kb}"
    first = _seed(
        database, tenant.workspace_id, kb, "Dense winner", [1.0] + [0.0] * 383
    )
    second = _seed(
        database, tenant.workspace_id, kb, "Reranked", [0.8, 0.6] + [0.0] * 382
    )
    _seed(
        database, tenant.workspace_id, kb, "Below threshold", [0.0, 1.0] + [0.0] * 382
    )
    _seed(
        database, tenant.workspace_id, kb, "Deleted", [1.0] + [0.0] * 383, visible=False
    )
    foreign_doc = _seed(
        database, foreign.workspace_id, foreign_kb, "Foreign", [1.0] + [0.0] * 383
    )
    payload = {"query": "Which is first?", "top_k": 1}
    dense = client.post(f"{url}/retrieve", headers=viewer, json=payload)
    assert dense.status_code == 200, dense.text
    dense_hit = dense.json()["hits"][0]
    assert dense_hit["citation"]["document_id"] == str(first)
    assert dense_hit["dense_score"] == 1 and dense_hit["rerank_score"] is None
    assert scorer.candidates == [] and generator.calls == 0

    reranked = client.post(
        f"{url}/retrieve", headers=viewer, json={**payload, "ranking_mode": "reranked"}
    )
    assert reranked.status_code == 200, reranked.text
    reranked_data = reranked.json()
    assert reranked_data["candidate_count"] == 3
    reranked_hit = reranked_data["hits"][0]
    assert reranked_hit["citation"]["document_id"] == str(second)
    assert reranked_hit["dense_score"] == pytest.approx(0.8)
    assert reranked_hit["rerank_score"] == 1
    assert scorer.candidates == ["Dense winner", "Reranked"]

    answer = client.post(
        f"{url}/generate", headers=viewer, json={**payload, "ranking_mode": "reranked"}
    )
    assert answer.status_code == 200
    assert answer.json()["citations"] == [reranked_hit["citation"]]
    generator.invent_citation = True
    invented = client.post(f"{url}/generate", headers=viewer, json=payload).json()
    assert invented["abstained"] and invented["citations"] == []

    for filters in (
        {"document_ids": [str(foreign_doc)]},
        {"content_type": "application/pdf"},
        {"created_from": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
    ):
        empty = client.post(
            f"{url}/generate", headers=viewer, json={**payload, "filters": filters}
        )
        assert empty.status_code == 200 and empty.json()["abstained"]
    assert generator.calls == 2

    scorer.invalid = True
    assert (
        client.post(
            f"{url}/retrieve",
            headers=viewer,
            json={**payload, "ranking_mode": "reranked"},
        ).status_code
        == 503
    )
    assert (
        client.post(f"{url}/retrieve", headers=other, json=payload).status_code == 404
    )
    accounts = ServiceAccounts(database.runtime)
    account = accounts.create(
        tenant.owner_id, tenant.workspace_id, "Reader", None, ["workspace:read"]
    )
    key = accounts.issue(
        tenant.owner_id, tenant.workspace_id, account.id, ["workspace:read"], 1
    )
    assert (
        client.post(
            f"{url}/retrieve",
            headers={"Authorization": f"Bearer {key.api_key}"},
            json=payload,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{url}/retrieve",
            headers={"Authorization": "Bearer ke_pi_v1_invalid"},
            json=payload,
        ).status_code
        == 401
    )

    assert (
        client.put(
            f"{url}/retrieval-config",
            headers=owner,
            json={"top_k": 7, "ranking_mode": "reranked"},
        ).status_code
        == 200
    )
    assert client.put(
        f"{url}/retrieval-config", headers=owner, json={"top_k": 9}
    ).json() == {"top_k": 9, "ranking_mode": "reranked"}
    config = asdict(INDEXING)
    assert (
        client.put(
            f"{url}/indexing-config",
            headers=owner,
            json={
                **config,
                "expected_version": 1,
                "chunk_size": INDEXING.chunk_size + 1,
            },
        ).status_code
        == 200
    )
    compatible = client.post(
        f"{url}/retrieve", headers=viewer, json={**payload, "ranking_mode": "dense"}
    )
    assert compatible.json()["hits"][0]["citation"]["document_id"] == str(first)
    assert (
        client.put(
            f"{url}/indexing-config",
            headers=owner,
            json={
                **config,
                "expected_version": 2,
                "embedding_model_revision": "unsupported",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(f"{url}/retrieve", headers=viewer, json=payload).status_code == 422
    )
