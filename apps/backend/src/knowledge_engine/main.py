import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Response, status
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from knowledge_engine.core.config import DatabaseSettings, Settings
from knowledge_engine.core.database import create_database_engine, database_is_ready
from knowledge_engine.core.logging import configure_logging
from knowledge_engine.core.metrics import MetricsSettings, install_metrics
from knowledge_engine.core.openapi import API_VERSION, operation_id
from knowledge_engine.core.rate_limit import RateLimitSettings, create_rate_limiter
from knowledge_engine.documents.processing import (
    EmbeddingCatalog,
    RemoteEmbeddingModel,
)
from knowledge_engine.documents.remote_embeddings import (
    EmbeddingSettings,
    create_remote_embedder,
)
from knowledge_engine.documents.routes import create_document_router
from knowledge_engine.documents.storage import S3Storage, SourceStorage, StorageSettings
from knowledge_engine.evaluation.pricing import EvaluationPricing
from knowledge_engine.evaluation.routes import create_evaluation_router
from knowledge_engine.evaluation.runner import EvaluationRunner
from knowledge_engine.generation.providers import GenerationSettings, create_generator
from knowledge_engine.generation.service import Generator
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.routes import (
    create_identity_router,
    create_principal_authenticator,
)
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.knowledge_bases.routes import create_knowledge_base_router
from knowledge_engine.provisioning.routes import create_provisioning_router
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
from knowledge_engine.retrieval.routes import create_retrieval_router
from knowledge_engine.retrieval.service import Retrieval
from knowledge_engine.service_accounts.routes import create_service_account_router
from knowledge_engine.workers.ingestion import load_sentence_transformer
from knowledge_engine.workspaces.routes import create_workspace_router

logger = logging.getLogger(__name__)


class HealthStatus(BaseModel):
    status: Literal["ok", "unavailable"]


def create_app(
    database_settings: DatabaseSettings | None = None,
    auth_settings: AuthSettings | None = None,
    source_storage: SourceStorage | None = None,
    query_encoder: QueryEncoder | None = None,
    reranker: Reranker | None = None,
    generator: Generator | None = None,
    query_rewriter: QueryRewriter | None = None,
    remote_embedder: RemoteEmbeddingModel | None = None,
    rate_limit_settings: RateLimitSettings | None = None,
    metrics_settings: MetricsSettings | None = None,
) -> FastAPI:
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_database_engine(
        database_settings if database_settings is not None else DatabaseSettings()
    )

    if source_storage is None:
        try:
            source_storage = S3Storage(StorageSettings())
        except ValidationError:
            pass  # Object storage is optional for headless management.

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            evaluation_runner.close()
            engine.dispose()

    app = FastAPI(
        title="Knowledge Engine",
        version=API_VERSION,
        description=(
            "Multi-tenant knowledge and retrieval API. Paths under /v1 follow "
            "the compatibility policy in docs/api/versioning.md."
        ),
        lifespan=lifespan,
        generate_unique_id_function=operation_id,
    )
    install_metrics(app, metrics_settings or MetricsSettings())
    authenticate = create_principal_authenticator(
        engine,
        auth_settings if auth_settings is not None else AuthSettings(),
        create_rate_limiter(rate_limit_settings or RateLimitSettings()),
    )
    app.include_router(create_identity_router(engine, authenticate))
    app.include_router(create_workspace_router(engine, authenticate))
    app.include_router(create_service_account_router(engine, authenticate))
    app.include_router(create_provisioning_router(engine))
    app.include_router(create_knowledge_base_router(engine, authenticate))

    if remote_embedder is None:
        remote_embedder = create_remote_embedder(EmbeddingSettings())
    embeddings = EmbeddingCatalog(load_sentence_transformer, remote_embedder)
    app.include_router(
        create_document_router(engine, authenticate, source_storage, embeddings)
    )

    if reranker is None and settings.reranker_enabled:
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
    evaluation_runner = EvaluationRunner(retrieval, generator, EvaluationPricing())
    app.include_router(
        create_evaluation_router(engine, authenticate, evaluation_runner)
    )
    app.include_router(
        create_retrieval_router(
            engine,
            authenticate,
            encoders,
            reranker,
            generator,
            query_rewriter,
        )
    )

    @app.get("/health/live", tags=["health"])
    def liveness() -> HealthStatus:
        return HealthStatus(status="ok")

    @app.get(
        "/health/ready",
        tags=["health"],
        responses={503: {"model": HealthStatus, "description": "Database unavailable"}},
    )
    def readiness(response: Response) -> HealthStatus:
        try:
            if database_is_ready(engine):
                return HealthStatus(status="ok")
            logger.warning("Database readiness prerequisites are missing")
        except SQLAlchemyError:
            logger.warning("Database readiness check failed")

        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthStatus(status="unavailable")

    return app
