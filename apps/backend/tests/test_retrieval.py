from collections.abc import Sequence
from uuid import uuid4

import pytest

from knowledge_engine.retrieval import providers
from knowledge_engine.retrieval.models import (
    Citation,
    ModelIdentity,
    RetrievalUnavailable,
    SearchHit,
)
from knowledge_engine.retrieval.service import _rerank


class Tokenizer:
    def encode(self, text: str, *, add_special_tokens: bool) -> list[int]:
        assert not add_special_tokens
        return list(map(ord, text))

    def decode(self, tokens: list[int], *, clean_up_tokenization_spaces: bool) -> str:
        assert not clean_up_tokenization_spaces
        return "".join(map(chr, tokens))

    def num_special_tokens_to_add(self, *, pair: bool) -> int:
        assert pair
        return 3


class CrossEncoder:
    tokenizer = Tokenizer()

    def predict(
        self, pairs: list[tuple[str, str]], *, batch_size: int, show_progress_bar: bool
    ) -> Sequence[float]:
        assert pairs == [("query " * 50, "p" * 209)]
        assert batch_size == 8
        assert not show_progress_bar
        return [0.75]


def test_cross_encoder_truncates_only_the_passage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(providers, "_load_cross_encoder", CrossEncoder)
    assert providers.LocalCrossEncoder().score("query " * 50, ["p" * 600]) == [0.75]


class Scores:
    identity = ModelIdentity("test", "r1")

    def __init__(self, values: list[float]) -> None:
        self.values = values

    def score(self, query: str, passages: list[str]) -> Sequence[float]:
        return self.values


def test_reranking_preserves_dense_order_on_ties_and_citation_identity() -> None:
    hits = [
        SearchHit(Citation(str(i), uuid4(), uuid4(), 1, i, "f", "text/plain"), "t", 0.5)
        for i in range(3)
    ]
    ranked = _rerank(Scores([1, 1, 2]), "query", hits)
    assert [hit.citation for hit in ranked] == [
        hits[2].citation,
        hits[0].citation,
        hits[1].citation,
    ]
    assert [hit.dense_score for hit in ranked] == [0.5] * 3


@pytest.mark.parametrize("invalid", [[], [float("inf")], [1.0, 2.0]])
def test_reranker_rejects_bad_output(invalid: list[float]) -> None:
    hit = SearchHit(Citation("id", uuid4(), uuid4(), 1, 0, "f", "text/plain"), "t", 0.5)
    with pytest.raises(RetrievalUnavailable):
        _rerank(Scores(invalid), "query", [hit])
