from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from importlib import import_module
from threading import BoundedSemaphore
from typing import Protocol, cast

from knowledge_engine.documents.processing import (
    LOCAL_IDENTITY,
    MODEL_CHUNK_LIMIT,
    InvalidSource,
    RemoteEmbeddingModel,
)
from knowledge_engine.retrieval.models import ModelIdentity, QueryExceedsTokenWindow
from knowledge_engine.workers.ingestion import load_sentence_transformer

DENSE_IDENTITY = LOCAL_IDENTITY
CROSS_ENCODER_ID = "cross-encoder/ms-marco-MiniLM-L6-v2"
CROSS_ENCODER_REVISION = "233902d25c440f23af6f7d6e94d2946bac0bee0a"
_CROSS_ENCODER_TOKENS = 512


class _Inference:
    def __init__(self) -> None:
        self._slot = BoundedSemaphore(1)
        self._thread = ThreadPoolExecutor(max_workers=1)

    def run[T](self, call: Callable[[], T]) -> T:
        if not self._slot.acquire(blocking=False):
            raise RuntimeError("Model inference is busy")
        try:
            future = self._thread.submit(call)
        except RuntimeError:
            self._slot.release()
            raise
        future.add_done_callback(lambda _future: self._slot.release())
        return future.result(timeout=30)


class QueryEncoder(Protocol):
    @property
    def identity(self) -> ModelIdentity: ...

    def encode(self, query: str) -> Sequence[float]: ...


class QueryRewriter(Protocol):
    @property
    def model(self) -> str: ...

    def rewrite(self, query: str) -> str: ...


class Reranker(Protocol):
    @property
    def identity(self) -> ModelIdentity: ...

    def score(self, query: str, passages: list[str]) -> Sequence[float]: ...


class LocalQueryEncoder:
    identity = DENSE_IDENTITY

    def __init__(self) -> None:
        self._inference = _Inference()

    def encode(self, query: str) -> Sequence[float]:
        def compute() -> Sequence[float]:
            model = load_sentence_transformer()
            if len(model.tokens(query)) > MODEL_CHUNK_LIMIT:
                raise QueryExceedsTokenWindow
            return model.embed([query])[0]

        return self._inference.run(compute)


class RemoteQueryEncoder:
    """Encodes questions with the same remote model used for indexing."""

    def __init__(self, model: RemoteEmbeddingModel) -> None:
        self.model = model
        self.identity = model.identity

    def encode(self, query: str) -> Sequence[float]:
        try:
            return self.model.embed([query])[0]
        except InvalidSource:
            raise QueryExceedsTokenWindow from None


@cache
def _load_cross_encoder() -> CrossEncoderModel:
    constructor = import_module("sentence_transformers").CrossEncoder
    return cast(
        CrossEncoderModel,
        constructor(
            CROSS_ENCODER_ID,
            revision=CROSS_ENCODER_REVISION,
            device="cpu",
            max_length=_CROSS_ENCODER_TOKENS,
            model_kwargs={"use_safetensors": True},
            trust_remote_code=False,
        ),
    )


class CrossEncoderTokenizer(Protocol):
    def encode(self, text: str, *, add_special_tokens: bool) -> list[int]: ...

    def decode(
        self, tokens: list[int], *, clean_up_tokenization_spaces: bool
    ) -> str: ...

    def num_special_tokens_to_add(self, *, pair: bool) -> int: ...


class CrossEncoderModel(Protocol):
    @property
    def tokenizer(self) -> CrossEncoderTokenizer: ...

    def predict(
        self, pairs: list[tuple[str, str]], *, batch_size: int, show_progress_bar: bool
    ) -> Sequence[float]: ...


class LocalCrossEncoder:
    identity = ModelIdentity(CROSS_ENCODER_ID, CROSS_ENCODER_REVISION)

    def __init__(self) -> None:
        self._inference = _Inference()

    def score(self, query: str, passages: list[str]) -> Sequence[float]:
        return self._inference.run(lambda: self._score(query, passages))

    def _score(self, query: str, passages: list[str]) -> Sequence[float]:
        model = _load_cross_encoder()
        tokenizer = model.tokenizer
        query_tokens = tokenizer.encode(query, add_special_tokens=False)
        budget = (
            _CROSS_ENCODER_TOKENS
            - len(query_tokens)
            - tokenizer.num_special_tokens_to_add(pair=True)
        )
        if budget < 1:
            raise QueryExceedsTokenWindow
        values = model.predict(
            [
                (query, _truncate_passage(tokenizer, passage, budget))
                for passage in passages
            ],
            batch_size=8,
            show_progress_bar=False,
        )
        return [float(value) for value in values]


def _truncate_passage(
    tokenizer: CrossEncoderTokenizer, passage: str, budget: int
) -> str:
    tokens = tokenizer.encode(passage, add_special_tokens=False)
    if len(tokens) <= budget:
        return passage
    tokens = tokens[:budget]
    while tokens:
        shortened = tokenizer.decode(tokens, clean_up_tokenization_spaces=False)
        overflow = len(tokenizer.encode(shortened, add_special_tokens=False)) - budget
        if overflow <= 0:
            return shortened
        tokens = tokens[:-overflow]
    return ""
