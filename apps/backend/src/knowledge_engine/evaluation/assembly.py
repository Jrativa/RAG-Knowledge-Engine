"""Build the retrieval and generation stack shared by the API and workers."""

from sqlalchemy import Engine

from knowledge_engine.documents.processing import RemoteEmbeddingModel
from knowledge_engine.evaluation.pricing import EvaluationPricing
from knowledge_engine.evaluation.runner import EvaluationRunner
from knowledge_engine.generation.providers import GenerationSettings, create_generator
from knowledge_engine.generation.service import Generator
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.retrieval.providers import (
    LocalCrossEncoder,
    LocalQueryEncoder,
    QueryEncoder,
    QueryRewriter,
    RemoteQueryEncoder,
    Reranker,
)
from knowledge_engine.retrieval.repository import CandidateSearch
from knowledge_engine.retrieval.rewrite import RewriteSettings, create_rewriter
from knowledge_engine.retrieval.service import Retrieval


def create_evaluation_runner(
    engine: Engine,
    *,
    reranker_enabled: bool,
    remote_embedder: RemoteEmbeddingModel | None,
    query_encoder: QueryEncoder | None = None,
    reranker: Reranker | None = None,
    generator: Generator | None = None,
    query_rewriter: QueryRewriter | None = None,
) -> EvaluationRunner:
    """Arguments override the providers configured in the environment."""
    if reranker is None and reranker_enabled:
        reranker = LocalCrossEncoder()
    if generator is None:
        generator = create_generator(GenerationSettings())
    if query_rewriter is None:
        query_rewriter = create_rewriter(RewriteSettings())
    encoders: list[QueryEncoder] = [query_encoder or LocalQueryEncoder()]
    if remote_embedder is not None:
        encoders.append(RemoteQueryEncoder(remote_embedder))
    retrieval = Retrieval(
        KnowledgeBases(engine),
        CandidateSearch(engine),
        encoders,
        reranker,
        query_rewriter,
    )
    return EvaluationRunner(retrieval, generator, EvaluationPricing())
