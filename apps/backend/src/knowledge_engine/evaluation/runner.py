from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from decimal import Decimal
from threading import BoundedSemaphore
from time import monotonic

from knowledge_engine.core.usage import TokenUsage
from knowledge_engine.evaluation.metrics import (
    GENERATION_METRICS,
    RETRIEVAL_METRICS,
    aggregate,
    generation_metrics,
    retrieval_metrics,
)
from knowledge_engine.evaluation.models import (
    DatasetVersion,
    EvaluationCase,
    Experiment,
    Report,
    RunRequest,
)
from knowledge_engine.evaluation.pricing import EvaluationPricing, estimate
from knowledge_engine.evaluation.repository import (
    EvaluationDeadlineExceeded,
    Evaluations,
    ReportSaved,
    digest,
)
from knowledge_engine.generation.service import (
    MAX_EVIDENCE_CHARACTERS,
    MAX_EVIDENCE_CHUNKS,
    GenerationUnavailable,
    Generator,
    generate_answer,
)
from knowledge_engine.retrieval.models import (
    MetadataFilters,
    ModelIdentity,
    QueryExceedsTokenWindow,
    RetrievalResult,
    RetrievalUnavailable,
    SearchHit,
    UnsupportedQueryModel,
)
from knowledge_engine.retrieval.service import Retrieval
from knowledge_engine.workspaces.models import WorkspaceConflict

# Synchronous requests hold an API process, so they stay small.
MAX_CASE_EXECUTIONS = 16
DEADLINE_SECONDS = 120
# Queued runs execute in a worker. The lease in migration 0017 outlasts this.
MAX_RUN_CASE_EXECUTIONS = 200
RUN_DEADLINE_SECONDS = 600


class InvalidEvaluation(ValueError):
    pass


class EvaluationUnavailable(Exception):
    pass


class EvaluationTimeLimit(EvaluationUnavailable):
    pass


def _check_deadline(deadline: float) -> None:
    if monotonic() >= deadline:
        raise EvaluationTimeLimit("Evaluation time limit exceeded")


def _milliseconds(started: float) -> float:
    return (monotonic() - started) * 1000


def _hit_data(hit: SearchHit, rank: int) -> dict[str, object]:
    source = hit.citation
    return {
        "rank": rank,
        "citation_id": source.id,
        "document_id": str(source.document_id),
        "generation_id": str(source.generation_id),
        "ordinal": source.ordinal,
        "indexing_version": source.indexing_version,
        "dense_score": hit.dense_score,
        "dense_rank": hit.dense_rank,
        "lexical_score": hit.lexical_score,
        "lexical_rank": hit.lexical_rank,
        "fusion_score": hit.fusion_score,
        "rerank_score": hit.rerank_score,
    }


class EvaluationRunner:
    def __init__(
        self,
        retrieval: Retrieval,
        generator: Generator | None,
        pricing: EvaluationPricing,
    ) -> None:
        self.retrieval = retrieval
        self.generator = generator
        self.pricing = pricing
        self._slot = BoundedSemaphore(1)
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="evaluation"
        )

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def check_size(
        version: DatasetVersion, request: RunRequest, max_executions: int
    ) -> None:
        if len(version.cases) * len(request.configurations) > max_executions:
            raise InvalidEvaluation(
                f"At most {max_executions} case executions per report"
            )

    def execute(
        self,
        repository: Evaluations,
        request: RunRequest,
        *,
        on_saved: ReportSaved | None = None,
    ) -> Report:
        """Run a queued evaluation in the calling thread, as the requester."""
        version = repository.version(
            request.dataset_id, request.dataset_version, write=True
        )
        try:
            return self._run(
                repository,
                version,
                request,
                monotonic() + RUN_DEADLINE_SECONDS,
                MAX_RUN_CASE_EXECUTIONS,
                on_saved,
            )
        except EvaluationDeadlineExceeded:
            raise EvaluationTimeLimit("Evaluation time limit exceeded") from None

    def run(self, repository: Evaluations, request: RunRequest) -> Report:
        version = repository.version(
            request.dataset_id, request.dataset_version, write=True
        )
        if not self._slot.acquire(blocking=False):
            raise EvaluationUnavailable("An evaluation is already running")
        deadline = monotonic() + DEADLINE_SECONDS
        try:
            future = self._executor.submit(
                self._run, repository, version, request, deadline, MAX_CASE_EXECUTIONS
            )
        except RuntimeError:
            self._slot.release()
            raise
        future.add_done_callback(lambda _: self._slot.release())
        try:
            return future.result(timeout=DEADLINE_SECONDS)
        except (TimeoutError, EvaluationDeadlineExceeded):
            raise EvaluationTimeLimit("Evaluation time limit exceeded") from None

    def _run(
        self,
        repository: Evaluations,
        version: DatasetVersion,
        request: RunRequest,
        deadline: float,
        max_executions: int,
        on_saved: ReportSaved | None = None,
    ) -> Report:
        started = monotonic()
        self.check_size(version, request, max_executions)
        profile = self.retrieval.bases.profile(
            repository.actor, repository.workspace, repository.kb
        )
        indexing = profile.version
        repository.check(version, indexing)
        context: RetrievalResult | None = None
        if any(config.kind == "long_context" for config in request.configurations):
            hits = repository.context(version, indexing)
            if (
                len(hits) > MAX_EVIDENCE_CHUNKS
                or sum(len(hit.content) for hit in hits) > MAX_EVIDENCE_CHARACTERS
            ):
                raise InvalidEvaluation(
                    "Full corpus exceeds the long-context evidence budget"
                )
            if {hit.citation.document_id for hit in hits} != {
                doc.document_id for doc in version.corpus
            }:
                raise WorkspaceConflict("Full corpus is unavailable")
            context = RetrievalResult(
                repository.workspace,
                repository.kb,
                "dense",
                None,
                None,
                len(hits),
                None,
                hits,
            )
        encoder = self.retrieval.encoder_for(profile.config)
        embedding = encoder.identity if encoder is not None else None
        experiments = [
            self._experiment(
                repository, version, indexing, config, context, deadline, embedding
            )
            for config in request.configurations
        ]
        payload: dict[str, object] = {
            "schema_version": 1,
            "algorithm_version": "evaluation-v1",
            "workspace_id": str(repository.workspace),
            "knowledge_base_id": str(repository.kb),
            "dataset_digest": version.digest,
            "corpus": [doc.model_dump(mode="json") for doc in version.corpus],
            "active_indexing_profile": {"version": indexing, **asdict(profile.config)},
            "pricing": self.pricing.model_dump(mode="json"),
            "elapsed_ms": _milliseconds(started),
            "experiments": experiments,
        }
        _check_deadline(deadline)
        return repository.save(
            version, indexing, payload, deadline=deadline, on_saved=on_saved
        )

    def _experiment(
        self,
        repository: Evaluations,
        version: DatasetVersion,
        indexing: int,
        config: Experiment,
        context: RetrievalResult | None,
        deadline: float,
        embedding: ModelIdentity | None,
    ) -> dict[str, object]:
        started = monotonic()
        snapshots: list[dict[str, object]] = []
        search_scores: list[dict[str, float | None]] = []
        answer_scores: list[dict[str, float | None]] = []
        failed = 0
        operation_usage: dict[str, list[TokenUsage | None]] = {
            "rewrite": [],
            "generation": [],
        }
        for case in version.cases:
            _check_deadline(deadline)
            repository.check(version, indexing)
            _check_deadline(deadline)
            row = self._case(
                repository, version, indexing, config, case, context, deadline
            )
            snapshots.append(row[0])
            if row[1] is not None:
                search_scores.append(row[1])
            if row[2] is not None:
                answer_scores.append(row[2])
            for stage, counts in row[3].items():
                operation_usage[stage].extend(counts)
            failed += row[0]["error"] is not None

        reranker = self.retrieval.reranker
        rewriter = self.retrieval.rewriter
        models = {
            "embedding": asdict(embedding)
            if embedding is not None
            and config.kind != "long_context"
            and config.strategy != "lexical"
            else None,
            "reranker": asdict(reranker.identity)
            if config.kind != "long_context"
            and config.ranking_mode == "reranked"
            and reranker is not None
            else None,
            "rewrite": {"id": rewriter.model, "revision": None}
            if config.kind != "long_context"
            and config.query_rewrite == "ollama"
            and rewriter is not None
            else None,
            "generation": {"id": self.generator.model, "revision": None}
            if config.kind != "retrieval" and self.generator is not None
            else None,
        }
        snapshot = {
            "settings": config.model_dump(mode="json"),
            "models": models,
            "indexing_version": indexing,
        }
        elapsed = monotonic() - started
        return {
            "configuration": snapshot,
            "configuration_digest": digest(snapshot),
            "retrieval_metrics": aggregate(search_scores, RETRIEVAL_METRICS)
            if config.kind != "long_context"
            else None,
            "generation_metrics": aggregate(answer_scores, GENERATION_METRICS)
            if config.kind != "retrieval"
            else None,
            "elapsed_ms": elapsed * 1000,
            "cases_per_second": len(snapshots) / elapsed if elapsed else None,
            "failed_cases": failed,
            "successful_cases": len(snapshots) - failed,
            "usage": {
                stage: self._usage(stage, counts)
                for stage, counts in operation_usage.items()
            },
            "cases": snapshots,
        }

    def _case(
        self,
        repository: Evaluations,
        version: DatasetVersion,
        indexing: int,
        config: Experiment,
        case: EvaluationCase,
        context: RetrievalResult | None,
        deadline: float,
    ) -> tuple[
        dict[str, object],
        dict[str, float | None] | None,
        dict[str, float | None] | None,
        dict[str, list[TokenUsage | None]],
    ]:
        started = monotonic()
        row: dict[str, object] = {
            "id": case.id,
            "error": None,
            "retrieval_ms": None,
            "generation_ms": None,
        }
        search_scores = answer_scores = None
        calls: dict[str, list[TokenUsage | None]] = {"rewrite": [], "generation": []}

        try:
            if config.kind == "long_context":
                assert context is not None
                result = context
            else:
                stage_started = monotonic()
                try:
                    result = self.retrieval.retrieve(
                        repository.actor,
                        repository.workspace,
                        repository.kb,
                        case.query,
                        MetadataFilters(
                            document_ids=tuple(
                                doc.document_id for doc in version.corpus
                            )
                        ),
                        config.top_k,
                        config.ranking_mode,
                        config.strategy,
                        config.query_rewrite,
                        record_rewrite_usage=calls["rewrite"].append,
                    )
                finally:
                    row["retrieval_ms"] = _milliseconds(stage_started)
                sources = {
                    (doc.document_id, doc.generation_id) for doc in version.corpus
                }
                if any(
                    (hit.citation.document_id, hit.citation.generation_id)
                    not in sources
                    for hit in result.hits
                ):
                    raise WorkspaceConflict("Evaluation corpus changed")
                search_scores = retrieval_metrics(
                    [hit.citation.document_id for hit in result.hits],
                    case.relevance,
                    config.top_k,
                )
                row["candidate_count"] = result.candidate_count
                row["hits"] = [
                    _hit_data(hit, rank)
                    for rank, hit in enumerate(result.hits, start=1)
                ]
            if config.kind != "retrieval":
                _check_deadline(deadline)
                repository.check(version, indexing)
                _check_deadline(deadline)
                stage_started = monotonic()
                try:
                    answer = generate_answer(
                        self.generator,
                        case.query,
                        result,
                        record_usage=calls["generation"].append,
                    )
                finally:
                    row["generation_ms"] = _milliseconds(stage_started)
                answer_scores = generation_metrics(case, answer)
                row["abstained"] = answer.abstained
                row["citations"] = [citation.id for citation in answer.citations]
        except (
            RetrievalUnavailable,
            QueryExceedsTokenWindow,
            UnsupportedQueryModel,
        ) as error:
            row["error"] = {
                RetrievalUnavailable: "retrieval_unavailable",
                QueryExceedsTokenWindow: "query_token_limit",
                UnsupportedQueryModel: "unsupported_query_model",
            }.get(type(error), "retrieval_unavailable")
            if (
                config.kind != "long_context"
                and config.query_rewrite == "ollama"
                and not calls["rewrite"]
            ):
                calls["rewrite"].append(None)
        except GenerationUnavailable:
            row["error"] = "generation_unavailable"
            if not calls["generation"]:
                calls["generation"].append(None)
        row["retrieval_metrics"] = search_scores
        row["generation_metrics"] = answer_scores
        row["elapsed_ms"] = _milliseconds(started)
        row["usage"] = {
            stage: self._usage(stage, counts) for stage, counts in calls.items()
        }
        _check_deadline(deadline)
        return row, search_scores, answer_scores, calls

    def _usage(self, stage: str, counts: list[TokenUsage | None]) -> dict[str, object]:
        known = [usage for usage in counts if usage is not None]
        complete = (
            TokenUsage(
                sum(usage.prompt_tokens for usage in known),
                sum(usage.output_tokens for usage in known),
            )
            if known and len(known) == len(counts)
            else None
        )
        rates: tuple[Decimal | None, Decimal | None] = (
            (
                self.pricing.generation_input_usd_per_million,
                self.pricing.generation_output_usd_per_million,
            )
            if stage == "generation"
            else (
                self.pricing.rewrite_input_usd_per_million,
                self.pricing.rewrite_output_usd_per_million,
            )
        )
        return {
            "measured_calls": len(known),
            "expected_usage_records": len(counts),
            "tokens": asdict(complete) if complete is not None else None,
            "estimated_usd": estimate(complete, *rates),
        }
