"""Approximate dense search: index use, recall, filters, and tenant isolation."""

import math
import os
import random
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import DisposableDatabase
from sqlalchemy import Engine, event, text
from test_knowledge_bases_postgres import _scope

from knowledge_engine.core.database import create_database_engine
from knowledge_engine.knowledge_bases.models import IndexingConfig, RetrievalConfig
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.retrieval.models import MetadataFilters, ModelIdentity
from knowledge_engine.retrieval.repository import CandidateSearch

pytestmark = [pytest.mark.integration, pytest.mark.hnsw_integration]

MODEL = ModelIdentity("hnsw-test", "v1", 384)
# Raise it to measure larger collections, for example 50000.
CHUNKS = int(os.environ.get("KE_HNSW_TEST_CHUNKS", "4000"))
INDEX = "document_chunks_embedding_hnsw_384"
CLUSTERS = 200


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("head")
    return disposable_database


def _knowledge_base(database: DisposableDatabase) -> tuple[UUID, UUID, UUID]:
    scope = _scope(database)
    kb = KnowledgeBases(database.runtime).create(
        scope.owner_id,
        scope.workspace_id,
        "Vectors",
        None,
        IndexingConfig(
            embedding_model_id=MODEL.id,
            embedding_model_revision=MODEL.revision,
            embedding_dimensions=384,
            chunk_size=128,
            chunk_overlap=16,
        ),
        RetrievalConfig(top_k=10),
    )
    return scope.owner_id, scope.workspace_id, kb.id


def _seed(
    database: DisposableDatabase,
    workspace: UUID,
    kb: UUID,
    chunks: int,
    *,
    near: list[float] | None = None,
    clusters: int = 0,
) -> UUID:
    """Seed one published document with uniform, clustered, or nearby chunks.

    Real embeddings form clusters; uniform noise is the hardest case for HNSW.
    """
    document, job = uuid4(), uuid4()
    params = {"workspace": workspace, "kb": kb, "doc": document, "job": job}
    with database.owner.begin() as connection:
        # Building the HNSW graph row by row is slower than the usual statement.
        connection.execute(text("SET LOCAL statement_timeout = '30min'"))
        connection.execute(
            text(
                "INSERT INTO knowledge_engine.documents "
                "(id, workspace_id, knowledge_base_id, filename, content_type, "
                "content_sha256, byte_size, upload_key, upload_version, state) "
                "VALUES (:doc, :workspace, :kb, 'vectors.txt', 'text/plain', "
                "encode(sha256(convert_to(CAST(:doc AS text), 'UTF8')), 'hex'), "
                "10, CAST(:doc AS text), 1, 'ready')"
            ),
            params,
        )
        connection.execute(
            text(
                "INSERT INTO knowledge_engine.ingestion_jobs "
                "(id, workspace_id, knowledge_base_id, document_id, "
                "indexing_version, kind, status) "
                "VALUES (:job, :workspace, :kb, :doc, 1, 'index', 'succeeded')"
            ),
            params,
        )
        # The correlated reference to g gives every chunk its own vector.
        connection.execute(
            text(
                "INSERT INTO knowledge_engine.document_chunks "
                "(workspace_id, knowledge_base_id, document_id, generation_id, "
                "indexing_version, ordinal, content, embedding_dimensions, embedding) "
                "SELECT :workspace, :kb, :doc, :job, 1, g, 'chunk ' || g, 384, "
                "CAST((SELECT array_agg(coalesce((CAST(:near AS float8[]))[i], 0) "
                "+ CASE WHEN :clusters > 0 THEN 0.5 * sin((g % :clusters) * 7919.0 "
                "+ i * 104729.0) ELSE 0 END "
                "+ :noise * (random() - 0.5) ORDER BY i) "
                "FROM generate_series(1, 384) AS i WHERE g >= 0) AS public.vector) "
                "FROM generate_series(0, :count - 1) AS g"
            ),
            {
                **params,
                "count": chunks,
                "near": near,
                "clusters": clusters,
                "noise": 0.01 if near is not None else 0.4 if clusters else 1.0,
            },
        )
        connection.execute(
            text(
                "UPDATE knowledge_engine.documents SET current_generation = :job "
                "WHERE id = :doc"
            ),
            params,
        )
        connection.execute(text("ANALYZE knowledge_engine.document_chunks"))
    return document


def _exact(database: DisposableDatabase) -> Engine:
    """A runtime engine whose planner cannot use indexes for ordering."""
    engine = create_database_engine(database.settings)

    @event.listens_for(engine, "connect")
    def disable_index_scans(connection: object, _record: object) -> None:
        cursor = connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("SET enable_indexscan = off")
        cursor.close()
        connection.commit()  # type: ignore[attr-defined]

    return engine


def _index_scans(database: DisposableDatabase) -> int:
    with database.owner.connect() as connection:
        connection.execute(text("SELECT pg_stat_clear_snapshot()"))
        value = connection.scalar(
            text(
                "SELECT idx_scan FROM pg_stat_user_indexes "
                "WHERE schemaname = 'knowledge_engine' AND indexrelname = :name"
            ),
            {"name": INDEX},
        )
    assert isinstance(value, int)
    return value


def _query(cluster: int | None = None) -> list[float]:
    """A uniform random point, or a point near one of the seeded clusters."""
    generator = random.Random(7)
    if cluster is None:
        return [generator.uniform(-0.5, 0.5) for _ in range(384)]
    return [
        0.5 * math.sin(cluster * 7919.0 + i * 104729.0) + generator.uniform(-0.2, 0.2)
        for i in range(1, 385)
    ]


def test_indexes_exist_for_common_dimensions(database: DisposableDatabase) -> None:
    with database.owner.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT indexname, indexdef FROM pg_indexes "
                "WHERE schemaname = 'knowledge_engine' "
                "AND indexname LIKE 'document_chunks_embedding_hnsw_%' "
                "ORDER BY indexname"
            )
        ).all()
    assert [row.indexname.rsplit("_", 1)[1] for row in rows] == [
        "1024",
        "1536",
        "384",
        "768",
    ]
    assert all("USING hnsw" in row.indexdef for row in rows)
    assert all("WHERE (embedding_dimensions = " in row.indexdef for row in rows)


def test_approximate_search_uses_the_index_with_high_recall(
    database: DisposableDatabase,
) -> None:
    actor, workspace, kb = _knowledge_base(database)
    _seed(database, workspace, kb, CHUNKS, clusters=CLUSTERS)
    query = _query(cluster=3)
    before = _index_scans(database)

    started = monotonic()
    approximate = CandidateSearch(database.runtime).search(
        actor, workspace, kb, MetadataFilters(), 10, dense=(MODEL, query)
    )
    approximate_ms = (monotonic() - started) * 1000
    exact_engine = _exact(database)
    try:
        started = monotonic()
        exact = CandidateSearch(exact_engine).search(
            actor, workspace, kb, MetadataFilters(), 10, dense=(MODEL, query)
        )
        exact_ms = (monotonic() - started) * 1000
    finally:
        exact_engine.dispose()

    found = {(hit.citation.document_id, hit.citation.ordinal) for hit in approximate}
    expected = {(hit.citation.document_id, hit.citation.ordinal) for hit in exact}
    recall = len(found & expected) / len(expected)
    print(f"recall@10={recall:.2f} hnsw={approximate_ms:.1f}ms exact={exact_ms:.1f}ms")
    assert len(approximate) == 10
    assert recall >= 0.8
    scores = [hit.dense_score for hit in approximate if hit.dense_score is not None]
    assert len(scores) == 10
    assert scores == sorted(scores, reverse=True)

    # An idle backend publishes its statistics within about ten seconds.
    deadline = monotonic() + 15
    while _index_scans(database) == before and monotonic() < deadline:
        sleep(0.2)
    assert _index_scans(database) > before


def test_approximate_search_stays_in_its_tenant_and_filters(
    database: DisposableDatabase,
) -> None:
    query = _query()
    actor, workspace, kb = _knowledge_base(database)
    _, other_workspace, other_kb = _knowledge_base(database)
    # Another tenant holds the closest vectors, and in far greater number.
    _seed(database, other_workspace, other_kb, CHUNKS, near=query)
    ours = _seed(database, workspace, kb, 50)
    hidden = _seed(database, workspace, kb, 50)

    search = CandidateSearch(database.runtime)
    hits = search.search(
        actor, workspace, kb, MetadataFilters(), 20, dense=(MODEL, query)
    )
    assert len(hits) == 20
    assert {hit.citation.document_id for hit in hits} <= {ours, hidden}

    filtered = search.search(
        actor,
        workspace,
        kb,
        MetadataFilters(document_ids=(ours,)),
        20,
        dense=(MODEL, query),
    )
    assert len(filtered) == 20
    assert {hit.citation.document_id for hit in filtered} == {ours}

    with database.owner.begin() as connection:
        connection.execute(
            text(
                "UPDATE knowledge_engine.documents "
                "SET deleted_at = statement_timestamp() WHERE id = :doc"
            ),
            {"doc": hidden},
        )
    visible = search.search(
        actor, workspace, kb, MetadataFilters(), 100, dense=(MODEL, query)
    )
    assert {hit.citation.document_id for hit in visible} == {ours}
    assert len(visible) == 50


def test_downgrade_restores_exact_search(database: DisposableDatabase) -> None:
    actor, workspace, kb = _knowledge_base(database)
    _seed(database, workspace, kb, 30)
    with pytest.MonkeyPatch.context() as env:
        env.setenv("KE_DB_USER", "ke_migrate")
        env.setenv("KE_DB_PASSWORD", database.migration_password.get_secret_value())
        command.downgrade(Config("alembic.ini"), "0015")
    try:
        with database.owner.connect() as connection:
            indexes = connection.scalar(
                text(
                    "SELECT count(*) FROM pg_indexes "
                    "WHERE indexname LIKE 'document_chunks_embedding_hnsw_%'"
                )
            )
            settings = connection.scalar(
                text(
                    "SELECT proconfig FROM pg_proc "
                    "WHERE oid = 'knowledge_engine.dense_search'::regproc"
                )
            )
        assert indexes == 0
        assert settings == ["search_path=pg_catalog, pg_temp"]
        hits = CandidateSearch(database.runtime).search(
            actor, workspace, kb, MetadataFilters(), 10, dense=(MODEL, _query())
        )
        assert len(hits) == 10
    finally:
        database.upgrade("head")
