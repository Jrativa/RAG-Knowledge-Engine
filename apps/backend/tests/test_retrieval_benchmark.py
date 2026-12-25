"""Opt-in dense/hybrid comparison using the runtime search path and real embeddings."""

import json
from math import ceil, fsum
from statistics import median
from time import perf_counter
from uuid import UUID

import pytest
from conftest import DisposableDatabase
from test_document_processing import INDEXING
from test_knowledge_bases_postgres import _scope
from test_retrieval_postgres import _seed
from test_retrieval_postgres import database as database

from knowledge_engine.knowledge_bases.models import RetrievalConfig, RetrievalStrategy
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.retrieval.models import MetadataFilters
from knowledge_engine.retrieval.providers import DENSE_IDENTITY, LocalQueryEncoder
from knowledge_engine.retrieval.repository import CandidateSearch
from knowledge_engine.retrieval.service import Retrieval
from knowledge_engine.workers.ingestion import load_sentence_transformer

pytestmark = [pytest.mark.integration, pytest.mark.retrieval_benchmark]

_PASSAGES = {
    "credential_rotation": (
        "Create a second API key, move the integration, and revoke the old key."
    ),
    "credential_expiry": "Service API keys expire after 30 days by default.",
    "certificate": "Reload the reverse proxy after replacing its certificate.",
    "fence": (
        "Indexing error KE-831 means the worker lost its generation lease. "
        "Retry the job."
    ),
    "bad_format": (
        "Indexing error KE-813 means the file format is unsupported. Convert it to PDF."
    ),
    "bad_encoding": "Indexing error KE-318 means plain text must be saved as UTF-8.",
    "queue": "A pending upload is queued while the worker indexes the source.",
    "deletion": "Deleted documents disappear from search before storage cleanup.",
    "slug": "Rename a workspace using Settings. Existing links remain valid.",
    "cancellation": "To stop your subscription, select Cancel in the billing portal.",
    "refund": "Changing plans mid-cycle applies a prorated credit to your next bill.",
    "support": "Contact account support to request deletion of your profile.",
}
_QUERIES = {
    "How do we roll API credentials without downtime?": "credential_rotation",
    "What is indexing error KE-831?": "fence",
    "Indexing error KE-318": "bad_encoding",
    "How long do service keys last by default?": "credential_expiry",
    "How do I stop a recurring plan payment?": "cancellation",
    "What happens to search results after document removal?": "deletion",
}
_MODES: tuple[RetrievalStrategy, ...] = ("dense", "hybrid")
_TOP_K = 3


def test_compare_dense_and_hybrid(database: DisposableDatabase) -> None:
    scope = _scope(database)
    bases = KnowledgeBases(database.runtime)
    kb = bases.create(
        scope.owner_id,
        scope.workspace_id,
        "Retrieval comparison",
        None,
        INDEXING,
        RetrievalConfig(_TOP_K),
    )
    vectors = load_sentence_transformer().embed(list(_PASSAGES.values()))
    labels: dict[UUID, str] = {}
    for (label, passage), vector in zip(_PASSAGES.items(), vectors, strict=True):
        doc = _seed(database, scope.workspace_id, kb.id, passage, list(vector))
        labels[doc] = label
    search = Retrieval(
        bases, CandidateSearch(database.runtime), [LocalQueryEncoder()], None
    )

    def query(text: str, mode: RetrievalStrategy) -> tuple[list[str], int, float]:
        started = perf_counter()
        response = search.retrieve(
            scope.owner_id,
            scope.workspace_id,
            kb.id,
            text,
            MetadataFilters(),
            _TOP_K,
            "dense",
            mode,
            "none",
        )
        ms = (perf_counter() - started) * 1000
        return (
            [labels[hit.citation.document_id] for hit in response.hits],
            response.candidate_count,
            ms,
        )

    for mode in _MODES:
        query(next(iter(_QUERIES)), mode)
    ranks: dict[RetrievalStrategy, list[int | None]] = {mode: [] for mode in _MODES}
    timings: dict[RetrievalStrategy, list[float]] = {mode: [] for mode in _MODES}
    per_query = []
    for index, (question, relevant) in enumerate(_QUERIES.items()):
        detail: dict[str, object] = {"query": question, "relevant": relevant}
        order = _MODES if index % 2 == 0 else _MODES[::-1]
        for mode in order:
            hits, candidate_count, ms = query(question, mode)
            rank = hits.index(relevant) + 1 if relevant in hits else None
            ranks[mode].append(rank)
            timings[mode].append(ms)
            detail[mode] = {
                "hits": hits,
                "relevant_rank": rank,
                "candidates": candidate_count,
            }
        per_query.append(detail)

    metrics = {}
    for mode in _MODES:
        times = sorted(timings[mode])
        metrics[mode] = {
            "recall@3": fsum(rank is not None for rank in ranks[mode]) / len(_QUERIES),
            "mrr@3": fsum(1 / rank for rank in ranks[mode] if rank) / len(_QUERIES),
            "p50_ms": median(times),
            "p95_ms": times[ceil(0.95 * len(times)) - 1],
        }
    print(
        json.dumps(
            {
                "dataset": "synthetic hybrid retrieval v1",
                "embedding": DENSE_IDENTITY.id,
                "embedding_revision": DENSE_IDENTITY.revision,
                "metrics": metrics,
                "results": per_query,
            },
            indent=2,
        )
    )
