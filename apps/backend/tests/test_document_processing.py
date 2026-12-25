import io
import sys
from collections.abc import Sequence
from dataclasses import replace
from types import ModuleType

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from knowledge_engine.documents.processing import (
    MODEL_DIMENSIONS,
    MODEL_ID,
    MODEL_REVISION,
    EmbeddingCatalog,
    InvalidSource,
    ModelUnavailable,
    character_chunks,
    compute_chunks,
    extract_text,
)
from knowledge_engine.knowledge_bases.models import IndexingConfig
from knowledge_engine.retrieval.models import ModelIdentity

INDEXING = IndexingConfig(MODEL_ID, MODEL_REVISION, MODEL_DIMENSIONS, 4, 1)


class FakeModel:
    def tokens(self, content: str) -> list[int]:
        return list(map(ord, content))

    def decode(self, tokens: list[int]) -> str:
        return "".join(map(chr, tokens))

    def embed(self, texts: list[str]) -> Sequence[Sequence[float]]:
        return [[1.0] + [0.0] * (MODEL_DIMENSIONS - 1) for _ in texts]


def test_token_chunk_overlap() -> None:
    chunks = compute_chunks(
        extract_text(b"abcdefgh", "text/plain"), INDEXING, FakeModel()
    )
    assert [chunk["content"] for chunk in chunks] == ["abcd", "defg", "gh"]
    assert all(len(chunk["embedding"]) == MODEL_DIMENSIONS for chunk in chunks)


@pytest.mark.parametrize("content", [b"\xff", b"\0", b" "])
def test_reject_invalid_text(content: bytes) -> None:
    with pytest.raises(InvalidSource):
        extract_text(content, "text/plain")


def test_extracts_pdf_text() -> None:
    pdf = PdfWriter()
    page = pdf.add_blank_page(width=72, height=72)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        }
    )
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 10 10 Td (Sample PDF) Tj ET")
    page[NameObject("/Contents")] = content
    stream = io.BytesIO()
    pdf.write(stream)
    assert extract_text(stream.getvalue(), "application/pdf").strip() == "Sample PDF"


def test_pdf_rejects_encrypted_or_textless_source() -> None:
    for password in (None, "test"):
        pdf = PdfWriter()
        pdf.add_blank_page(width=72, height=72)
        if password is not None:
            pdf.encrypt(password)
        stream = io.BytesIO()
        pdf.write(stream)
        with pytest.raises(InvalidSource):
            extract_text(stream.getvalue(), "application/pdf")


@pytest.mark.parametrize(
    "config",
    [
        IndexingConfig(MODEL_ID, MODEL_REVISION, 383, 4, 1),
        IndexingConfig(MODEL_ID, "other", MODEL_DIMENSIONS, 4, 1),
        IndexingConfig(MODEL_ID, MODEL_REVISION, MODEL_DIMENSIONS, 255, 1),
        IndexingConfig(MODEL_ID, MODEL_REVISION, MODEL_DIMENSIONS, 4, 4),
    ],
)
def test_reject_incompatible_profile(config: IndexingConfig) -> None:
    assert not EmbeddingCatalog(FakeModel).executable(config)


class FakeRemote:
    identity = ModelIdentity("hosted-embedder", "2026-01", 8)
    max_input_tokens = 100

    def embed(self, texts: list[str]) -> Sequence[Sequence[float]]:
        return [[1.0] + [0.0] * 7 for _ in texts]


_REMOTE = IndexingConfig("hosted-embedder", "2026-01", 8, 100, 10, "characters")


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (_REMOTE, True),
        (replace(_REMOTE, chunk_unit="tokens"), False),
        (replace(_REMOTE, chunk_size=101), False),
        (replace(_REMOTE, embedding_model_revision="2026-02"), False),
        (replace(_REMOTE, embedding_dimensions=9), False),
        (replace(INDEXING, chunk_unit="characters"), True),
    ],
)
def test_catalog_matches_exact_identity_and_window(
    config: IndexingConfig, expected: bool
) -> None:
    catalog = EmbeddingCatalog(FakeModel, FakeRemote())
    assert catalog.executable(config) is expected
    if not expected:
        with pytest.raises(ModelUnavailable):
            catalog.indexer(config)


def test_catalog_without_remote_rejects_remote_profiles() -> None:
    assert not EmbeddingCatalog(FakeModel).executable(_REMOTE)
    assert EmbeddingCatalog(FakeModel).executable(INDEXING)


def test_remote_profile_indexes_with_character_chunks() -> None:
    remote = FakeRemote()
    catalog = EmbeddingCatalog(FakeModel, remote)
    config = replace(_REMOTE, chunk_size=20, chunk_overlap=0)
    chunks = compute_chunks(
        "First paragraph.\n\nSecond one here.", config, catalog.indexer(config)
    )
    assert [chunk["content"] for chunk in chunks] == [
        "First paragraph.",
        "Second one here.",
    ]
    assert all(len(chunk["embedding"]) == 8 for chunk in chunks)


def test_token_profiles_require_a_tokenizer() -> None:
    with pytest.raises(ModelUnavailable):
        compute_chunks("text", replace(_REMOTE, chunk_unit="tokens"), FakeRemote())


def test_character_chunks_prefer_paragraph_and_sentence_boundaries() -> None:
    text = "Alpha beta. Gamma delta.\n\nEpsilon zeta eta theta."
    assert character_chunks(text, 30, 0) == [
        "Alpha beta. Gamma delta.",
        "Epsilon zeta eta theta.",
    ]
    assert character_chunks(text, 14, 0) == [
        "Alpha beta.",
        "Gamma delta.",
        "Epsilon zeta",
        "eta theta.",
    ]


def test_character_chunks_respect_size_and_carry_overlap() -> None:
    text = " ".join(f"word{index:02d}" for index in range(40))
    chunks = character_chunks(text, 50, 14)
    assert all(len(chunk) <= 50 for chunk in chunks)
    for previous, current in zip(chunks, chunks[1:], strict=False):
        assert current.split()[0] in previous.split()
    words = {word for chunk in chunks for word in chunk.split()}
    assert words == set(text.split())
    assert character_chunks(text, 50, 14) == chunks


def test_character_chunks_hard_split_unbroken_text() -> None:
    assert character_chunks("x" * 25, 10, 2) == ["x" * 10, "x" * 10, "x" * 5]


def test_character_chunks_bound_the_chunk_count() -> None:
    with pytest.raises(InvalidSource):
        character_chunks("a " * 3000, 2, 0)


def test_adapter_loads_the_pinned_model_on_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    from knowledge_engine.workers.ingestion import SentenceTransformerModel

    expected: dict[str, object] = {
        "revision": MODEL_REVISION,
        "device": "cpu",
        "trust_remote_code": False,
    }

    def load(model_id: str, **options: object) -> object:
        assert model_id == MODEL_ID
        assert options == expected
        return object()

    module = ModuleType("sentence_transformers")
    module.SentenceTransformer = load  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module.__name__, module)
    SentenceTransformerModel()
