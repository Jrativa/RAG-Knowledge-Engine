import math
from collections.abc import Callable, Sequence
from io import BytesIO
from typing import Protocol, TypedDict, runtime_checkable

from knowledge_engine.knowledge_bases.models import IndexingConfig
from knowledge_engine.retrieval.models import ModelIdentity

MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
MODEL_DIMENSIONS = 384
MODEL_CHUNK_LIMIT = 254
MAX_PAGES = 100
MAX_CHARACTERS = 1_000_000
MAX_CHUNKS = 2048
LOCAL_IDENTITY = ModelIdentity(MODEL_ID, MODEL_REVISION, MODEL_DIMENSIONS)
# Split at the coarsest boundary that fits, then at finer ones.
_SEPARATORS = ("\n\n", "\n", ". ", " ")


class InvalidSource(Exception):
    pass


class ModelUnavailable(Exception):
    pass


class IndexedChunk(TypedDict):
    content: str
    embedding: list[float]


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> Sequence[Sequence[float]]: ...


@runtime_checkable
class EmbeddingModel(Embedder, Protocol):
    """A local model whose tokenizer can drive token chunking."""

    def tokens(self, content: str) -> list[int]: ...
    def decode(self, tokens: list[int]) -> str: ...


class RemoteEmbeddingModel(Embedder, Protocol):
    """An embedding endpoint that accepts text and exposes no tokenizer."""

    @property
    def identity(self) -> ModelIdentity: ...

    @property
    def max_input_tokens(self) -> int: ...


def _identity(config: IndexingConfig) -> ModelIdentity:
    return ModelIdentity(
        config.embedding_model_id,
        config.embedding_model_revision,
        config.embedding_dimensions,
    )


class EmbeddingCatalog:
    """The embedding models this deployment can run, keyed by exact identity."""

    def __init__(
        self,
        local: Callable[[], EmbeddingModel],
        remote: RemoteEmbeddingModel | None = None,
    ) -> None:
        self.local = local
        self.remote = remote

    def executable(self, config: IndexingConfig) -> bool:
        if not 0 <= config.chunk_overlap < config.chunk_size:
            return False
        identity = _identity(config)
        if identity == LOCAL_IDENTITY:
            # WordPiece emits at most one token per character in practice, and
            # the model rejects any chunk beyond its window explicitly.
            return config.chunk_size <= MODEL_CHUNK_LIMIT
        if self.remote is not None and identity == self.remote.identity:
            # A remote endpoint has no tokenizer to count with, so it needs
            # character chunks that fit its declared token window.
            return (
                config.chunk_unit == "characters"
                and config.chunk_size <= self.remote.max_input_tokens
            )
        return False

    def indexer(self, config: IndexingConfig) -> Embedder:
        if not self.executable(config):
            raise ModelUnavailable("Unsupported indexing profile")
        if _identity(config) == LOCAL_IDENTITY:
            return self.local()
        assert self.remote is not None
        return self.remote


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


def _token_chunks(
    content: str, config: IndexingConfig, model: EmbeddingModel
) -> list[str]:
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
    return texts


def _pieces(text: str, size: int, separators: Sequence[str]) -> list[str]:
    """Split text into pieces of at most size characters, keeping separators."""
    if len(text) <= size:
        return [text]
    for position, separator in enumerate(separators):
        if separator not in text:
            continue
        parts = text.split(separator)
        pieces: list[str] = []
        for index, part in enumerate(parts):
            piece = part + separator if index < len(parts) - 1 else part
            if len(piece) <= size:
                pieces.append(piece)
            elif piece:
                pieces.extend(_pieces(piece, size, separators[position + 1 :]))
        return [piece for piece in pieces if piece]
    return [text[start : start + size] for start in range(0, len(text), size)]


def character_chunks(content: str, size: int, overlap: int) -> list[str]:
    """Pack boundary-aware pieces into chunks of at most size characters.

    Each new chunk starts with the trailing pieces of the previous one, up to
    overlap characters, so context at a boundary appears in both chunks.
    """
    chunks: list[str] = []
    window: list[str] = []
    length = 0
    for piece in _pieces(content, size, _SEPARATORS):
        if window and length + len(piece) > size:
            chunks.append("".join(window))
            if len(chunks) > MAX_CHUNKS:
                raise InvalidSource("Too many chunks")
            while window and (length > overlap or length + len(piece) > size):
                length -= len(window.pop(0))
        window.append(piece)
        length += len(piece)
    if window:
        chunks.append("".join(window))
    texts = [chunk.strip() for chunk in chunks if chunk.strip()]
    if len(texts) > MAX_CHUNKS:
        raise InvalidSource("Too many chunks")
    return texts


def compute_chunks(
    content: str, config: IndexingConfig, model: Embedder
) -> list[IndexedChunk]:
    if not 0 <= config.chunk_overlap < config.chunk_size:
        raise ModelUnavailable("Unsupported indexing profile")
    if config.chunk_unit == "characters":
        texts = character_chunks(content, config.chunk_size, config.chunk_overlap)
    elif isinstance(model, EmbeddingModel):
        texts = _token_chunks(content, config, model)
    else:
        raise ModelUnavailable("Token chunking needs a local tokenizer")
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
