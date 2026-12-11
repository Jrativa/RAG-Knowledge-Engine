import re
from collections import Counter
from collections.abc import Iterable
from math import log2
from uuid import UUID

from knowledge_engine.evaluation.models import EvaluationCase
from knowledge_engine.generation.service import GeneratedAnswer

RETRIEVAL_METRICS = ("precision_at_k", "recall_at_k", "reciprocal_rank", "ndcg_at_k")
GENERATION_METRICS = (
    "normalized_exact_match",
    "token_f1",
    "gold_source_citation_precision",
    "gold_source_citation_recall",
    "abstention_accuracy",
)


def retrieval_metrics(
    documents: list[UUID], relevance: dict[UUID, int], k: int
) -> dict[str, float | None]:
    relevant = {doc: grade for doc, grade in relevance.items() if grade > 0}
    if not relevant:
        return dict.fromkeys(RETRIEVAL_METRICS)
    seen: set[UUID] = set()
    matched = 0
    reciprocal_rank = 0.0
    dcg = 0.0
    for rank, document in enumerate(documents[:k], start=1):
        if document not in seen and (grade := relevant.get(document)):
            matched += 1
            if not reciprocal_rank:
                reciprocal_rank = 1 / rank
            dcg += (2**grade - 1) / log2(rank + 1)
        seen.add(document)
    ideal = sum(
        (2**grade - 1) / log2(rank + 1)
        for rank, grade in enumerate(
            sorted(relevant.values(), reverse=True)[:k], start=1
        )
    )
    return {
        "precision_at_k": matched / k,
        "recall_at_k": matched / len(relevant),
        "reciprocal_rank": reciprocal_rank,
        "ndcg_at_k": dcg / ideal,
    }


def generation_metrics(
    case: EvaluationCase, result: GeneratedAnswer
) -> dict[str, float | None]:
    exact = f1 = None
    if case.reference_answer is not None:
        actual = re.findall(r"\w+", (result.answer or "").casefold())
        expected = re.findall(r"\w+", case.reference_answer.casefold())
        exact = float(bool(result.answer) and actual == expected)
        common = sum((Counter(actual) & Counter(expected)).values())
        f1 = 2 * common / (len(actual) + len(expected)) if common else exact
    expected_sources = {
        document for document, grade in case.relevance.items() if grade > 0
    }
    cited = {citation.document_id for citation in result.citations}
    good_citations = len(cited & expected_sources)
    return {
        "normalized_exact_match": exact,
        "token_f1": f1,
        "gold_source_citation_precision": (
            good_citations / len(cited) if cited else 0.0
        )
        if expected_sources
        else None,
        "gold_source_citation_recall": (
            good_citations / len(expected_sources) if expected_sources else None
        ),
        "abstention_accuracy": (
            float(case.expected_abstention == result.abstained)
            if case.expected_abstention is not None
            else None
        ),
    }


def aggregate(
    rows: Iterable[dict[str, float | None]],
    names: tuple[str, ...] = (),
) -> dict[str, dict[str, float | int | None]]:
    values: dict[str, list[float]] = {name: [] for name in names}
    for row in rows:
        for name, score in row.items():
            recorded = values.setdefault(name, [])
            if score is not None:
                recorded.append(score)
    return {
        name: {
            "mean": sum(scores) / len(scores) if scores else None,
            "count": len(scores),
        }
        for name, scores in values.items()
    }
