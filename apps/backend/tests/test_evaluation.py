from decimal import Decimal
from uuid import uuid4

import pytest

from knowledge_engine.core.usage import TokenUsage
from knowledge_engine.evaluation.metrics import (
    GENERATION_METRICS,
    aggregate,
    generation_metrics,
    retrieval_metrics,
)
from knowledge_engine.evaluation.models import EvaluationCase
from knowledge_engine.evaluation.pricing import estimate
from knowledge_engine.generation.service import GeneratedAnswer
from knowledge_engine.retrieval.models import Citation, RetrievalResult


def test_retrieval_metrics_preserve_chunk_slots_and_graded_ideal_order() -> None:
    first, second, irrelevant = uuid4(), uuid4(), uuid4()
    scores = retrieval_metrics(
        [irrelevant, first, first, second], {first: 1, second: 3}, 3
    )
    assert scores["precision_at_k"] == pytest.approx(1 / 3)
    assert scores["recall_at_k"] == 0.5
    assert scores["reciprocal_rank"] == 0.5
    assert scores["ndcg_at_k"] == pytest.approx((1 / 1.5849625) / (7 + 1 / 1.5849625))
    assert all(value is None for value in retrieval_metrics([first], {}, 3).values())
    assert aggregate([scores, {"recall_at_k": None}])["recall_at_k"] == {
        "mean": 0.5,
        "count": 1,
    }


def test_generation_metrics_score_labels_and_citations_independently() -> None:
    workspace, kb, doc, other, generation = (uuid4() for _ in range(5))
    result = RetrievalResult(workspace, kb, "dense", None, None, 0, None, [])
    cited = [
        Citation(str(i), document, generation, 1, i, "sample.txt", "text/plain")
        for i, document in enumerate([doc, doc, other])
    ]
    expected = EvaluationCase(
        id="a",
        query="What color?",
        reference_answer="Blue green.",
        relevance={doc: 1},
        expected_abstention=False,
    )
    generated = GeneratedAnswer("BLUE, yellow", False, cited, None, result)
    assert generation_metrics(expected, generated) == {
        "normalized_exact_match": 0.0,
        "token_f1": 0.5,
        "gold_source_citation_precision": 0.5,
        "gold_source_citation_recall": 1.0,
        "abstention_accuracy": 1.0,
    }
    skipped = GeneratedAnswer(None, True, [], None, result)
    assert generation_metrics(expected, skipped)["abstention_accuracy"] == 0.0


def test_estimated_cost_requires_complete_usage_and_both_explicit_rates() -> None:
    usage = TokenUsage(200, 100)
    assert estimate(usage, Decimal("1.2"), Decimal("3")) == "0.00054"
    assert estimate(usage, Decimal("0"), Decimal("0")) == "0"
    assert estimate(usage, Decimal("1"), None) is None
    assert estimate(None, Decimal("1"), Decimal("2")) is None


def test_failed_stage_keeps_metric_denominators() -> None:
    assert aggregate([], GENERATION_METRICS) == {
        name: {"mean": None, "count": 0} for name in GENERATION_METRICS
    }
