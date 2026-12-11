import math
from collections.abc import Sequence
from io import BytesIO
from typing import Protocol, TypedDict

from knowledge_engine.knowledge_bases.models import IndexingConfig

MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
MODEL_DIMENSIONS = 384
MODEL_CHUNK_LIMIT = 254
MAX_PAGES = 100
MAX_CHARACTERS = 1_000_000
MAX_CHUNKS = 2048


class InvalidSource(Exception):
    pass


class ModelUnavailable(Exception):
    pass


class IndexedChunk(TypedDict):
    content: str
    embedding: list[float]


class EmbeddingModel(Protocol):
    def tokens(self, content: str) -> list[int]: ...
    def decode(self, tokens: list[int]) -> str: ...
    def embed(self, texts: list[str]) -> Sequence[Sequence[float]]: ...


def profile_is_executable(config: IndexingConfig) -> bool:
    return (
        config.embedding_model_id == MODEL_ID
        and config.embedding_model_revision == MODEL_REVISION
        and config.embedding_dimensions == MODEL_DIMENSIONS
        and 0 <= config.chunk_overlap < config.chunk_size <= MODEL_CHUNK_LIMIT
    )


def extract_text(data: bytes, content_type: str) -> str:
    if content_type == "text/plain":
        try:
            content = data.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise InvalidSource("Invalid UTF-8") from None
    else:
        content = _pdf_text(data)
    if len(content) > MAX_CHARACTERS or "\0" in content or not content.strip():
        raise InvalidSource("Source text is empty, invalid, or too large")
    return content


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted or len(reader.pages) > MAX_PAGES:
            raise InvalidSource("Unsupported PDF")
        pages: list[str] = []
        length = 0
        for page in reader.pages:
            page_text = page.extract_text()
            length += len(page_text)
            if length > MAX_CHARACTERS:
                raise InvalidSource("Source text is too large")
            pages.append(page_text)
        return "\n".join(pages)
    except (PyPdfError, ValueError, RecursionError, EOFError):
        raise InvalidSource("Invalid PDF") from None


def compute_chunks(
    content: str, config: IndexingConfig, model: EmbeddingModel
) -> list[IndexedChunk]:
    if not profile_is_executable(config):
        raise ModelUnavailable("Unsupported indexing profile")
    tokens = model.tokens(content)
    step = config.chunk_size - config.chunk_overlap
    texts: list[str] = []
    for offset in range(0, len(tokens), step):
        chunk = model.decode(tokens[offset : offset + config.chunk_size]).strip()
        if chunk:
            texts.append(chunk)
        if len(texts) > MAX_CHUNKS:
            raise InvalidSource("Too many chunks")
        if offset + config.chunk_size >= len(tokens):
            break
    if not texts:
        raise InvalidSource("No indexable chunks")
    vectors = model.embed(texts)
    if len(vectors) != len(texts):
        raise ModelUnavailable("Embedding count mismatch")
    result: list[IndexedChunk] = []
    for chunk, vector in zip(texts, vectors, strict=True):
        if len(vector) != config.embedding_dimensions or not all(
            map(math.isfinite, vector)
        ):
            raise ModelUnavailable("Invalid embeddings")
        result.append({"content": chunk, "embedding": list(vector)})
    return result
