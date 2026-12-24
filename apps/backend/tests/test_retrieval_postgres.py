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
from sqlalchemy.exc import DBAPIError
from test_document_processing import INDEXING
from test_identity import AUDIENCE, ISSUER, JWKS_URL
from test_identity import key_pair as key_pair
from test_knowledge_bases_postgres import _human, _scope
from test_workspaces_postgres import add_human

from knowledge_engine.generation.service import ModelAnswer
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.main import create_app
from knowledge_engine.retrieval.models import MetadataFilters, ModelIdentity, SearchHit
from knowledge_engine.retrieval.providers import DENSE_IDENTITY
from knowledge_engine.retrieval.repository import CandidateSearch
from knowledge_engine.service_accounts.models import ServiceScope
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workspaces.models import WorkspaceNotFound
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
        self.query: str | None = None

    def score(self, query: str, passages: list[str]) -> Sequence[float]:
        self.query = query
        self.candidates = passages
        if self.invalid:
            return [float("nan")] * len(passages)
        return [float(i) for i in range(len(passages))]


class Generator:
    model = "test-generator"

    def __init__(self) -> None:
        self.calls = 0
        self.query: str | None = None
        self.invent_citation = False

    def answer(self, query: str, evidence: list[SearchHit]) -> ModelAnswer:
        self.query = query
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
    assert isinstance(kb, UUID)
    disposable_database.upgrade("0009")
    existing = _seed(
        disposable_database,
        scope.workspace_id,
        kb,
        "preserved history",
        [1.0] + [0.0] * 383,
    )
    disposable_database.upgrade("head")
    settings = KnowledgeBases(disposable_database.runtime).retrieval(
        scope.owner_id, scope.workspace_id, kb
    )
    assert (settings.ranking_mode, settings.strategy, settings.query_rewrite) == (
        "dense",
        "dense",
        "none",
    )
    hits = CandidateSearch(disposable_database.runtime).search(
        scope.owner_id,
        scope.workspace_id,
        kb,
        MetadataFilters(),
        1,
        lexical="preserved history",
    )
    assert [hit.citation.document_id for hit in hits] == [existing]
    return disposable_database


class Rewriter:
    model = "test-rewriter"

    def __init__(self) -> None:
        self.queries: list[str] = []
        self.invalid = False

    def rewrite(self, query: str) -> str:
        self.queries.append(query)
        return " " if self.invalid else "kestrel"


@pytest.fixture
def rewriter() -> Rewriter:
    return Rewriter()


@pytest.fixture
def api(
    database: DisposableDatabase,
    monkeypatch: pytest.MonkeyPatch,
    rewriter: Rewriter,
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
        query_rewriter=rewriter,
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
    published: bool = True,
    job_status: str = "succeeded",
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
        "status": job_status,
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
                "'index', :status)"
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
        if not published:
            return document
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
    ).json() == {
        "top_k": 9,
        "ranking_mode": "reranked",
        "strategy": "dense",
        "query_rewrite": "none",
    }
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


def test_lexical_and_hybrid_are_scoped_and_keep_the_original_question(
    database: DisposableDatabase,
    api: tuple[TestClient, Scorer, Generator],
    key_pair: tuple[RSAPrivateKey, PyJWK],
    rewriter: Rewriter,
) -> None:
    client, scorer, generator = api
    tenant, foreign = _scope(database), _scope(database)
    owner = _human(key_pair[0], tenant.owner_subject)
    other = _human(key_pair[0], foreign.owner_subject)
    settings = {
        "name": "Searchable hybrid",
        "indexing_config": asdict(INDEXING),
        "retrieval_config": {
            "top_k": 5,
            "strategy": "hybrid",
            "query_rewrite": "ollama",
        },
    }
    kb = UUID(client.post(tenant.url, json=settings, headers=owner).json()["id"])
    foreign_kb = UUID(
        client.post(foreign.url, json=settings, headers=other).json()["id"]
    )
    url = f"{tenant.url}/{kb}"
    dense_vector = [1.0] + [0.0] * 383
    orthogonal_vector = [0.0, 1.0] + [0.0] * 382
    dense_only = _seed(database, tenant.workspace_id, kb, "eagle", dense_vector)
    overlap = _seed(
        database,
        tenant.workspace_id,
        kb,
        "kestrel kestrel",
        [0.8, 0.6] + [0.0] * 382,
    )
    lexical_only = _seed(
        database, tenant.workspace_id, kb, "kestrel", orthogonal_vector
    )
    foreign_doc = _seed(
        database,
        foreign.workspace_id,
        foreign_kb,
        "kestrel kestrel kestrel",
        dense_vector,
    )
    _seed(
        database,
        tenant.workspace_id,
        kb,
        "kestrel deleted",
        dense_vector,
        visible=False,
    )
    _seed(
        database,
        tenant.workspace_id,
        kb,
        "kestrel pending",
        dense_vector,
        published=False,
    )
    _seed(
        database,
        tenant.workspace_id,
        kb,
        "kestrel failed",
        dense_vector,
        job_status="failed",
    )

    question = "What do I need to know about this bird?"
    payload = {"query": question}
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
    assert rewriter.queries == []

    assert client.put(
        f"{url}/retrieval-config", headers=owner, json={"top_k": 4}
    ).json() == {
        "top_k": 4,
        "strategy": "hybrid",
        "ranking_mode": "dense",
        "query_rewrite": "ollama",
    }
    response = client.post(f"{url}/retrieve", headers=owner, json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["strategy"] == "hybrid" and result["candidate_count"] == 3
    assert (
        result["query_rewrite"] == "ollama"
        and result["rewrite_model"] == rewriter.model
    )
    assert rewriter.queries == [question]
    hits = result["hits"]
    assert hits[0]["citation"]["document_id"] == str(overlap)
    assert [hits[0]["dense_rank"], hits[0]["lexical_rank"]] == [2, 1]
    assert hits[0]["fusion_score"] == pytest.approx(1 / 62 + 1 / 61)
    by_id = {hit["citation"]["document_id"]: hit for hit in hits}
    assert set(by_id) == {str(overlap), str(dense_only), str(lexical_only)}
    assert by_id[str(lexical_only)]["dense_score"] is None
    assert by_id[str(dense_only)]["lexical_score"] is None

    generated = client.post(
        f"{url}/generate", headers=owner, json={**payload, "ranking_mode": "reranked"}
    )
    assert generated.status_code == 200, generated.text
    answer = generated.json()
    assert not answer["abstained"]
    assert answer["citations"] == [answer["retrieval"]["hits"][0]["citation"]]
    assert scorer.query == generator.query == question
    assert rewriter.queries == [question, question]

    excluded_filters: tuple[dict[str, object], ...] = (
        {"document_ids": []},
        {"document_ids": [str(foreign_doc)]},
        {"content_type": "application/pdf"},
        {"created_before": (datetime.now(UTC) - timedelta(days=1)).isoformat()},
    )
    for strategy in ("lexical", "hybrid"):
        for filters in excluded_filters:
            excluded = client.post(
                f"{url}/retrieve",
                headers=owner,
                json={**payload, "strategy": strategy, "filters": filters},
            )
            assert excluded.status_code == 200
            assert excluded.json()["hits"] == []

    with (
        database.runtime.connect() as conn,
        pytest.raises(DBAPIError, match="Resource not found"),
    ):
        conn.execute(
            text(
                "SELECT * FROM knowledge_engine.lexical_search("
                ":workspace, :kb, 'kestrel', NULL, NULL, NULL, NULL, 1)"
            ),
            {"workspace": tenant.workspace_id, "kb": kb},
        )
    with pytest.raises(WorkspaceNotFound):
        CandidateSearch(database.runtime).search(
            tenant.owner_id,
            tenant.workspace_id,
            foreign_kb,
            MetadataFilters(),
            1,
            lexical="kestrel",
        )

    assert (
        client.put(
            f"{url}/indexing-config",
            headers=owner,
            json={
                **asdict(INDEXING),
                "expected_version": 1,
                "embedding_model_revision": "unsupported",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(f"{url}/retrieve", headers=owner, json=payload).status_code == 422
    )
    lexical = client.post(
        f"{url}/retrieve",
        headers=owner,
        json={"query": "KESTREL", "strategy": "lexical", "query_rewrite": "none"},
    )
    assert lexical.status_code == 200, lexical.text
    assert lexical.json()["embedding_model"] is None
    assert {hit["citation"]["document_id"] for hit in lexical.json()["hits"]} == {
        str(overlap),
        str(lexical_only),
    }
    assert (
        client.post(
            f"{url}/retrieve",
            headers=owner,
            json={"query": "!!!", "strategy": "lexical", "query_rewrite": "none"},
        ).json()["hits"]
        == []
    )
    rewriter.invalid = True
    failed = client.post(
        f"{url}/retrieve", headers=owner, json={**payload, "strategy": "lexical"}
    )
    assert (
        failed.status_code == 503
        and failed.json()["detail"] == "Query rewriter unavailable"
    )


def test_scoped_service_keys_read_knowledge_bases_and_retrieve(
    database: DisposableDatabase,
    api: tuple[TestClient, Scorer, Generator],
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    client, _, generator = api
    tenant, foreign = _scope(database), _scope(database)
    owner = _human(key_pair[0], tenant.owner_subject)
    other = _human(key_pair[0], foreign.owner_subject)
    settings = {"name": "Service searchable", "indexing_config": asdict(INDEXING)}
    kb = UUID(client.post(tenant.url, json=settings, headers=owner).json()["id"])
    foreign_kb = UUID(
        client.post(foreign.url, json=settings, headers=other).json()["id"]
    )
    url = f"{tenant.url}/{kb}"
    vector = [1.0] + [0.0] * 383
    document = _seed(database, tenant.workspace_id, kb, "Service evidence", vector)
    _seed(database, foreign.workspace_id, foreign_kb, "Foreign evidence", vector)
    payload = {"query": "Which evidence?", "top_k": 1}

    accounts = ServiceAccounts(database.runtime)
    scopes: list[ServiceScope] = ["knowledge_bases:read", "retrieval:query"]
    account = accounts.create(
        tenant.owner_id, tenant.workspace_id, "Agent", None, scopes
    )

    def key(granted: list[ServiceScope]) -> tuple[UUID, dict[str, str]]:
        issued = accounts.issue(
            tenant.owner_id, tenant.workspace_id, account.id, granted, 1
        )
        return issued.key.id, {"Authorization": f"Bearer {issued.api_key}"}

    full_id, full = key(scopes)
    _, catalog = key(["knowledge_bases:read"])

    listed = client.get(tenant.url, headers=full)
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [str(kb)]
    for path in ("", "/retrieval-config", "/indexing-config", "/indexing-profiles"):
        assert client.get(f"{url}{path}", headers=catalog).status_code == 200, path

    retrieved = client.post(f"{url}/retrieve", headers=full, json=payload)
    assert retrieved.status_code == 200, retrieved.text
    hits = retrieved.json()["hits"]
    assert [hit["citation"]["document_id"] for hit in hits] == [str(document)]
    calls = generator.calls
    answer = client.post(f"{url}/generate", headers=full, json=payload)
    assert answer.status_code == 200, answer.text
    assert answer.json()["citations"] == [hits[0]["citation"]]
    assert generator.calls == calls + 1

    # A catalog-only key cannot search, and is rejected before generation.
    for action in ("retrieve", "generate"):
        denied = client.post(f"{url}/{action}", headers=catalog, json=payload)
        assert denied.status_code == 403, action
    assert generator.calls == calls + 1

    # Service keys stay read-only.
    assert client.patch(url, headers=full, json={"name": "Renamed"}).status_code == 403
    config = client.put(f"{url}/retrieval-config", headers=full, json={"top_k": 3})
    assert config.status_code == 403
    assert client.delete(url, headers=full).status_code == 403
    assert client.post(tenant.url, headers=full, json=settings).status_code == 403

    # Keys are bound to their workspace and cannot reach a foreign tenant.
    foreign_url = f"{foreign.url}/{foreign_kb}"
    assert client.get(foreign.url, headers=full).status_code == 404
    assert client.get(foreign_url, headers=full).status_code == 404
    assert (
        client.post(f"{foreign_url}/retrieve", headers=full, json=payload).status_code
        == 404
    )
    assert (
        client.post(
            f"{tenant.url}/{foreign_kb}/retrieve", headers=full, json=payload
        ).status_code
        == 404
    )

    # The database enforces the scope even when the API check is bypassed.
    catalog_id = accounts.issue(
        tenant.owner_id, tenant.workspace_id, account.id, ["knowledge_bases:read"], 1
    ).key.id
    with pytest.raises(WorkspaceNotFound):
        CandidateSearch(database.runtime).search(
            ServicePrincipal(account.id, tenant.workspace_id, catalog_id),
            tenant.workspace_id,
            kb,
            MetadataFilters(),
            1,
            lexical="evidence",
        )

    accounts.revoke(tenant.owner_id, tenant.workspace_id, account.id, full_id)
    assert client.get(url, headers=full).status_code == 401
    assert client.post(f"{url}/retrieve", headers=full, json=payload).status_code == 401
