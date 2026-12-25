import hashlib
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from functools import cache
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import Engine, text

from knowledge_engine.documents.processing import (
    MODEL_CHUNK_LIMIT,
    MODEL_ID,
    MODEL_REVISION,
    EmbeddingCatalog,
    EmbeddingModel,
    IndexedChunk,
    InvalidSource,
    ModelUnavailable,
    RemoteEmbeddingModel,
    compute_chunks,
    extract_text,
)
from knowledge_engine.documents.storage import SourceStorage, StorageError, source_key
from knowledge_engine.knowledge_bases.models import IndexingConfig

logger = logging.getLogger(__name__)


class SentenceTransformerModel:
    def __init__(self) -> None:
        from importlib import import_module

        SentenceTransformer = import_module("sentence_transformers").SentenceTransformer

        self.model = SentenceTransformer(
            MODEL_ID,
            revision=MODEL_REVISION,
            device="cpu",
            trust_remote_code=False,
        )

    def tokens(self, content: str) -> list[int]:
        return cast(
            list[int],
            self.model.tokenizer.encode(
                content, add_special_tokens=False, verbose=False
            ),
        )

    def decode(self, tokens: list[int]) -> str:
        return cast(str, self.model.tokenizer.decode(tokens, skip_special_tokens=True))

    def embed(self, texts: list[str]) -> Sequence[Sequence[float]]:
        if any(len(self.tokens(item)) > MODEL_CHUNK_LIMIT for item in texts):
            raise InvalidSource("Chunk exceeds tokenizer context")
        return cast(
            list[list[float]],
            self.model.encode(
                texts, batch_size=16, normalize_embeddings=True, show_progress_bar=False
            ).tolist(),
        )


@cache
def load_sentence_transformer() -> EmbeddingModel:
    try:
        return SentenceTransformerModel()
    except (ImportError, OSError, RuntimeError, ValueError):
        raise ModelUnavailable("Model unavailable") from None


class IngestionWorker:
    def __init__(
        self,
        engine: Engine,
        storage: SourceStorage,
        model: Callable[[], EmbeddingModel] = load_sentence_transformer,
        remote: RemoteEmbeddingModel | None = None,
    ) -> None:
        self.engine = engine
        self.storage = storage
        self.embeddings = EmbeddingCatalog(model, remote)

    def dispatch(self, publish: Callable[[UUID], None]) -> None:
        claim = uuid4()
        with self.engine.begin() as connection:
            ids = connection.scalars(
                text("SELECT knowledge_engine.ingestion_dispatch(:claim)"),
                {"claim": claim},
            ).all()
        for job in ids:
            publish(job)
            with self.engine.begin() as connection:
                connection.execute(
                    text(
                        "SELECT knowledge_engine.ingestion_dispatch_ack(:job, :claim)"
                    ),
                    {"job": job, "claim": claim},
                )

    def process(self, job: UUID) -> bool:
        lease = uuid4()
        params = {"job": job, "lease": lease}
        with self.engine.begin() as connection:
            claimed = connection.scalar(
                text("SELECT knowledge_engine.ingestion_claim(:job, :lease)"), params
            )
        if claimed is None:
            return False

        chunks: list[IndexedChunk] | None = None
        failure: str | None = None
        retry = False
        key = source_key(
            UUID(claimed["workspace_id"]),
            UUID(claimed["knowledge_base_id"]),
            UUID(claimed["document_id"]),
        )
        try:
            if claimed["kind"] == "delete":
                self.storage.delete(key)
            else:
                chunks = self._index(claimed, key)
        except StorageError:
            failure, retry = "source_unavailable", True
        except InvalidSource:
            failure = "invalid_source"
        except ModelUnavailable:
            failure, retry = "model_unavailable", True
        except Exception:
            # Keep parser and model exception text out of diagnostics.
            failure, retry = "processing_failed", True
        with self.engine.begin() as connection:
            applied = connection.scalar(
                text(
                    "SELECT knowledge_engine.ingestion_finish("
                    ":job, :lease, CAST(:chunks AS jsonb), :failure, :retry)"
                ),
                {
                    **params,
                    "chunks": json.dumps(chunks, allow_nan=False)
                    if chunks is not None
                    else None,
                    "failure": failure,
                    "retry": retry,
                },
            )
        if failure is not None and applied:
            logger.warning(
                "Ingestion job failed", extra={"job_id": str(job), "outcome": failure}
            )
        return applied is True

    def _index(self, claimed: Mapping[str, Any], key: str) -> list[IndexedChunk]:
        data = self.storage.get(key)
        if (
            len(data) != claimed["byte_size"]
            or hashlib.sha256(data).hexdigest() != claimed["content_sha256"]
        ):
            raise StorageError("Source integrity check failed")
        profile = claimed["profile"]
        config = IndexingConfig(
            profile["embedding_model_id"],
            profile["embedding_model_revision"],
            profile["embedding_dimensions"],
            profile["chunk_size"],
            profile["chunk_overlap"],
            profile["chunk_unit"],
        )
        return compute_chunks(
            extract_text(data, claimed["content_type"]),
            config,
            self.embeddings.indexer(config),
        )
