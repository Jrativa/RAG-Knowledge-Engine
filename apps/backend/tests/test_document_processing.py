import io
from collections.abc import Sequence

import pytest
from pypdf import PdfWriter

from knowledge_engine.documents.processing import (
    MODEL_DIMENSIONS,
    MODEL_ID,
    MODEL_REVISION,
    InvalidSource,
    compute_chunks,
    extract_text,
    profile_is_executable,
)
from knowledge_engine.knowledge_bases.models import IndexingConfig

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
    assert not profile_is_executable(config)
