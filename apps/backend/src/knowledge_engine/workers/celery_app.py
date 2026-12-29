from functools import cache
from uuid import UUID

from celery import Celery  # type: ignore[import-untyped]
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from knowledge_engine.core.config import DatabaseSettings, Settings
from knowledge_engine.core.database import create_database_engine
from knowledge_engine.documents.remote_embeddings import (
    EmbeddingSettings,
    create_remote_embedder,
)
from knowledge_engine.documents.storage import S3Storage, StorageSettings
from knowledge_engine.evaluation.assembly import create_evaluation_runner
from knowledge_engine.workers.evaluation import EvaluationWorker
from knowledge_engine.workers.ingestion import IngestionWorker

# Evaluations run in their own worker process, started with
# "-Q evaluations", because they act as the requester through the runtime
# database role. Ingestion keeps the default queue and its own role.
EVALUATION_QUEUE = "evaluations"


class QueueSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KE_QUEUE_", hide_input_in_errors=True)

    broker_url: SecretStr


app = Celery(
    "knowledge_engine.ingestion", broker=QueueSettings().broker_url.get_secret_value()
)
app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_soft_time_limit=480,
    task_time_limit=540,
    worker_prefetch_multiplier=1,
    broker_connection_timeout=5,
    task_publish_retry_policy={"max_retries": 2},
    broker_transport_options={"visibility_timeout": 600, "socket_timeout": 5},
    task_routes={
        "knowledge_engine.run_evaluation": {"queue": EVALUATION_QUEUE},
        "knowledge_engine.dispatch_evaluations": {"queue": EVALUATION_QUEUE},
    },
    beat_schedule={
        "publish-ingestion-outbox": {
            "task": "knowledge_engine.dispatch_ingestion",
            "schedule": 5.0,
            "options": {"expires": 10},
        },
        "publish-evaluation-runs": {
            "task": "knowledge_engine.dispatch_evaluations",
            "schedule": 5.0,
            "options": {"expires": 10},
        },
    },
)


@cache
def worker() -> IngestionWorker:
    settings = DatabaseSettings()
    if settings.user != "ke_ingestion_worker":
        raise RuntimeError("Ingestion requires the dedicated database role")
    return IngestionWorker(
        create_database_engine(settings, statement_timeout_ms=30_000),
        S3Storage(StorageSettings()),
        remote=create_remote_embedder(EmbeddingSettings()),
    )


def process_ingestion(job: str) -> None:
    worker().process(UUID(job))


def dispatch_ingestion() -> None:
    worker().dispatch(
        lambda job: app.send_task("knowledge_engine.process_ingestion", args=[str(job)])
    )


app.task(name="knowledge_engine.process_ingestion")(process_ingestion)
app.task(name="knowledge_engine.dispatch_ingestion")(dispatch_ingestion)


@cache
def evaluation_worker() -> EvaluationWorker:
    settings = DatabaseSettings()
    if settings.user != "ke_runtime":
        raise RuntimeError("Evaluations require the runtime database role")
    engine = create_database_engine(settings)
    return EvaluationWorker(
        engine,
        create_evaluation_runner(
            engine,
            reranker_enabled=Settings().reranker_enabled,
            remote_embedder=create_remote_embedder(EmbeddingSettings()),
        ),
    )


def run_evaluation(run: str) -> None:
    evaluation_worker().process(UUID(run))


def dispatch_evaluations() -> None:
    evaluation_worker().dispatch(
        lambda run: app.send_task("knowledge_engine.run_evaluation", args=[str(run)])
    )


# The run deadline is 600 seconds and the database lease 15 minutes.
app.task(name="knowledge_engine.run_evaluation", soft_time_limit=660, time_limit=720)(
    run_evaluation
)
app.task(name="knowledge_engine.dispatch_evaluations")(dispatch_evaluations)
