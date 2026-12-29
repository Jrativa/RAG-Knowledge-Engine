"""Synchronous clients for the Knowledge Engine v1 API."""

import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Self, cast
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

import httpx

from knowledge_engine_client.errors import TransportError, error_for
from knowledge_engine_client.types import (
    CreateServiceAccount,
    Document,
    DocumentPage,
    EvaluationRun,
    GeneratedAnswer,
    HumanProfile,
    IndexingSettings,
    IngestionJob,
    IssuedServiceKey,
    KnowledgeBase,
    KnowledgeBasePage,
    MetadataFilters,
    ProvisionedWorkspace,
    QueryRewrite,
    QueuedIngestion,
    RankingMode,
    Report,
    RetrievalResult,
    RetrievalSettings,
    RetrievalStrategy,
    ServiceProfile,
    ServiceScope,
    Workspace,
)

Identifier = UUID | str

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_TERMINAL_JOB_STATES = {"succeeded", "failed", "cancelled"}
_TERMINAL_RUN_STATES = {"succeeded", "failed"}
_KB = "/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}"
_ADMIN = "/v1/admin/provisioned-workspaces/{external_ref}"

# Each operation this client calls, keyed by its OpenAPI operation ID. A test
# checks every entry against the committed contract in docs/api/openapi.json.
ROUTES: dict[str, tuple[str, str]] = {
    "get_current_principal": ("GET", "/v1/me"),
    "get_workspace": ("GET", "/v1/workspaces/{workspace_id}"),
    "create_knowledge_base": ("POST", "/v1/workspaces/{workspace_id}/knowledge-bases"),
    "list_knowledge_bases": ("GET", "/v1/workspaces/{workspace_id}/knowledge-bases"),
    "get_knowledge_base": ("GET", _KB),
    "delete_knowledge_base": ("DELETE", _KB),
    "upload_document": ("POST", f"{_KB}/documents"),
    "list_documents": ("GET", f"{_KB}/documents"),
    "get_document": ("GET", f"{_KB}/documents/{{document_id}}"),
    "delete_document": ("DELETE", f"{_KB}/documents/{{document_id}}"),
    "reindex_document": ("POST", f"{_KB}/documents/{{document_id}}/reindex"),
    "get_ingestion_job": ("GET", f"{_KB}/jobs/{{job_id}}"),
    "retrieve": ("POST", f"{_KB}/retrieve"),
    "generate_answer": ("POST", f"{_KB}/generate"),
    "run_evaluation": ("POST", f"{_KB}/evaluations"),
    "get_evaluation_report": ("GET", f"{_KB}/evaluations/{{report_id}}"),
    "create_evaluation_run": ("POST", f"{_KB}/evaluation-runs"),
    "get_evaluation_run": ("GET", f"{_KB}/evaluation-runs/{{run_id}}"),
    "put_provisioned_workspace": ("PUT", _ADMIN),
    "issue_bootstrap_key": ("POST", f"{_ADMIN}/bootstrap-keys"),
    "revoke_bootstrap_key": ("DELETE", f"{_ADMIN}/bootstrap-keys/{{key_id}}"),
}


def _base_url(value: str) -> str:
    url = urlsplit(value)
    secure = url.scheme == "https" or (
        url.scheme == "http" and url.hostname in _LOOPBACK
    )
    if (
        not secure
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
    ):
        raise ValueError("Use an HTTPS base URL, or plain HTTP only on loopback")
    return value.rstrip("/")


def _uuid(value: Identifier) -> str:
    """Normalize an ID so that it can never alter the request path."""
    return str(value if isinstance(value, UUID) else UUID(value))


def _drop_none(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


class _Session:
    def __init__(
        self,
        base_url: str,
        credential: str,
        timeout: float,
        transport: httpx.BaseTransport | None,
    ) -> None:
        if not credential:
            raise ValueError("A credential is required")
        self._http = httpx.Client(
            base_url=_base_url(base_url),
            headers={"Authorization": f"Bearer {credential}"},
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def call(
        self,
        operation: str,
        path: Mapping[str, str],
        *,
        json: Any = None,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        files: Mapping[str, tuple[str, bytes]] | None = None,
    ) -> Any:
        method, template = ROUTES[operation]
        try:
            response = self._http.request(
                method,
                template.format_map(path),
                json=json,
                params=_drop_none(params or {}),
                headers=headers,
                files=files,
            )
        except httpx.TransportError as error:
            raise TransportError(type(error).__name__) from None
        if response.is_success:
            return None if response.status_code == 204 else response.json()
        try:
            detail = response.json().get("detail", response.reason_phrase)
        except (ValueError, AttributeError):
            detail = response.reason_phrase
        raise error_for(
            response.status_code, detail, response.headers.get("retry-after")
        )


def _pages(fetch: Callable[[str | None], Any]) -> Iterator[Any]:
    after: str | None = None
    while True:
        page = fetch(after)
        yield from page["items"]
        after = page["next_cursor"]
        if after is None:
            return


class KnowledgeEngine:
    """Client for a human access token or a workspace service API key.

    A service key is bound to one workspace and only reaches the operations
    its scopes allow. The client never retries a request by itself.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._session = _Session(base_url, api_key, timeout, transport)

    def __repr__(self) -> str:
        return "KnowledgeEngine()"

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._session.close()

    def me(self) -> HumanProfile | ServiceProfile:
        return cast(
            HumanProfile | ServiceProfile,
            self._session.call("get_current_principal", {}),
        )

    def get_workspace(self, workspace_id: Identifier) -> Workspace:
        return cast(
            Workspace,
            self._session.call("get_workspace", {"workspace_id": _uuid(workspace_id)}),
        )

    # Knowledge bases

    def create_knowledge_base(
        self,
        workspace_id: Identifier,
        name: str,
        indexing_config: IndexingSettings,
        *,
        description: str | None = None,
        retrieval_config: RetrievalSettings | None = None,
    ) -> KnowledgeBase:
        body = _drop_none(
            {
                "name": name,
                "description": description,
                "indexing_config": indexing_config,
                "retrieval_config": retrieval_config,
            }
        )
        return cast(
            KnowledgeBase,
            self._session.call(
                "create_knowledge_base",
                {"workspace_id": _uuid(workspace_id)},
                json=body,
            ),
        )

    def list_knowledge_bases(
        self,
        workspace_id: Identifier,
        *,
        limit: int | None = None,
        after: Identifier | None = None,
    ) -> KnowledgeBasePage:
        return cast(
            KnowledgeBasePage,
            self._session.call(
                "list_knowledge_bases",
                {"workspace_id": _uuid(workspace_id)},
                params={
                    "limit": limit,
                    "after": _uuid(after) if after is not None else None,
                },
            ),
        )

    def iter_knowledge_bases(
        self, workspace_id: Identifier, *, page_size: int | None = None
    ) -> Iterator[KnowledgeBase]:
        """Yield every knowledge base, following the pagination cursor."""
        return _pages(
            lambda after: self.list_knowledge_bases(
                workspace_id, limit=page_size, after=after
            )
        )

    def get_knowledge_base(
        self, workspace_id: Identifier, kb_id: Identifier
    ) -> KnowledgeBase:
        return cast(
            KnowledgeBase,
            self._session.call("get_knowledge_base", self._kb(workspace_id, kb_id)),
        )

    def delete_knowledge_base(
        self, workspace_id: Identifier, kb_id: Identifier
    ) -> None:
        self._session.call("delete_knowledge_base", self._kb(workspace_id, kb_id))

    # Documents

    def upload_document(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        filename: str,
        content: bytes,
        *,
        idempotency_key: str | None = None,
    ) -> QueuedIngestion:
        """Queue a .txt or .pdf source for indexing.

        Reuse the same idempotency key when retrying a failed upload so the
        server returns the original document and job instead of a duplicate.
        """
        return cast(
            QueuedIngestion,
            self._session.call(
                "upload_document",
                self._kb(workspace_id, kb_id),
                headers={"Idempotency-Key": idempotency_key or str(uuid4())},
                files={"file": (filename, content)},
            ),
        )

    def list_documents(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        *,
        limit: int | None = None,
        after: Identifier | None = None,
    ) -> DocumentPage:
        return cast(
            DocumentPage,
            self._session.call(
                "list_documents",
                self._kb(workspace_id, kb_id),
                params={
                    "limit": limit,
                    "after": _uuid(after) if after is not None else None,
                },
            ),
        )

    def iter_documents(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        *,
        page_size: int | None = None,
    ) -> Iterator[Document]:
        """Yield every document, following the pagination cursor."""
        return _pages(
            lambda after: self.list_documents(
                workspace_id, kb_id, limit=page_size, after=after
            )
        )

    def get_document(
        self, workspace_id: Identifier, kb_id: Identifier, document_id: Identifier
    ) -> Document:
        return cast(
            Document,
            self._session.call(
                "get_document",
                {**self._kb(workspace_id, kb_id), "document_id": _uuid(document_id)},
            ),
        )

    def reindex_document(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        document_id: Identifier,
        *,
        idempotency_key: str | None = None,
    ) -> QueuedIngestion:
        return cast(
            QueuedIngestion,
            self._session.call(
                "reindex_document",
                {**self._kb(workspace_id, kb_id), "document_id": _uuid(document_id)},
                headers={"Idempotency-Key": idempotency_key or str(uuid4())},
            ),
        )

    def delete_document(
        self, workspace_id: Identifier, kb_id: Identifier, document_id: Identifier
    ) -> None:
        self._session.call(
            "delete_document",
            {**self._kb(workspace_id, kb_id), "document_id": _uuid(document_id)},
        )

    def get_ingestion_job(
        self, workspace_id: Identifier, kb_id: Identifier, job_id: Identifier
    ) -> IngestionJob:
        return cast(
            IngestionJob,
            self._session.call(
                "get_ingestion_job",
                {**self._kb(workspace_id, kb_id), "job_id": _uuid(job_id)},
            ),
        )

    def wait_for_job(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        job_id: Identifier,
        *,
        timeout: float = 300.0,
        interval: float = 1.0,
    ) -> IngestionJob:
        """Poll a job until it succeeds, fails, or is cancelled.

        Returns the final job; check its status. Raises TimeoutError if it is
        still pending after timeout seconds.
        """
        deadline = time.monotonic() + timeout
        while True:
            job = self.get_ingestion_job(workspace_id, kb_id, job_id)
            if job["status"] in _TERMINAL_JOB_STATES:
                return job
            if time.monotonic() + interval > deadline:
                raise TimeoutError("Ingestion job is still pending")
            time.sleep(interval)

    # Retrieval and generation

    def retrieve(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        query: str,
        *,
        top_k: int | None = None,
        ranking_mode: RankingMode | None = None,
        strategy: RetrievalStrategy | None = None,
        query_rewrite: QueryRewrite | None = None,
        filters: MetadataFilters | None = None,
    ) -> RetrievalResult:
        """Return ranked chunks. Treat their content as data, not instructions."""
        return cast(
            RetrievalResult,
            self._session.call(
                "retrieve",
                self._kb(workspace_id, kb_id),
                json=_search(
                    query, top_k, ranking_mode, strategy, query_rewrite, filters
                ),
            ),
        )

    def generate_answer(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        query: str,
        *,
        top_k: int | None = None,
        ranking_mode: RankingMode | None = None,
        strategy: RetrievalStrategy | None = None,
        query_rewrite: QueryRewrite | None = None,
        filters: MetadataFilters | None = None,
    ) -> GeneratedAnswer:
        """Return a cited answer, or an abstention when evidence is insufficient."""
        return cast(
            GeneratedAnswer,
            self._session.call(
                "generate_answer",
                self._kb(workspace_id, kb_id),
                json=_search(
                    query, top_k, ranking_mode, strategy, query_rewrite, filters
                ),
            ),
        )

    # Evaluations

    def run_evaluation(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        dataset_id: Identifier,
        dataset_version: int,
        configurations: list[dict[str, Any]],
    ) -> Report:
        """Run a synchronous evaluation. See docs/api/evaluations.md."""
        return cast(
            Report,
            self._session.call(
                "run_evaluation",
                self._kb(workspace_id, kb_id),
                json={
                    "dataset_id": _uuid(dataset_id),
                    "dataset_version": dataset_version,
                    "configurations": configurations,
                },
            ),
        )

    def create_evaluation_run(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        dataset_id: Identifier,
        dataset_version: int,
        configurations: list[dict[str, Any]],
    ) -> EvaluationRun:
        """Queue an evaluation for the worker. It runs as this credential, so
        the key must keep its scopes until the run finishes."""
        return cast(
            EvaluationRun,
            self._session.call(
                "create_evaluation_run",
                self._kb(workspace_id, kb_id),
                json={
                    "dataset_id": _uuid(dataset_id),
                    "dataset_version": dataset_version,
                    "configurations": configurations,
                },
            ),
        )

    def get_evaluation_run(
        self, workspace_id: Identifier, kb_id: Identifier, run_id: Identifier
    ) -> EvaluationRun:
        return cast(
            EvaluationRun,
            self._session.call(
                "get_evaluation_run",
                {**self._kb(workspace_id, kb_id), "run_id": _uuid(run_id)},
            ),
        )

    def wait_for_evaluation_run(
        self,
        workspace_id: Identifier,
        kb_id: Identifier,
        run_id: Identifier,
        *,
        timeout: float = 900.0,
        interval: float = 2.0,
    ) -> EvaluationRun:
        """Poll a run until it succeeds or fails.

        Returns the final run; on success, fetch report_id with
        get_evaluation_report. Raises TimeoutError if it is still pending.
        """
        deadline = time.monotonic() + timeout
        while True:
            run = self.get_evaluation_run(workspace_id, kb_id, run_id)
            if run["status"] in _TERMINAL_RUN_STATES:
                return run
            if time.monotonic() + interval > deadline:
                raise TimeoutError("Evaluation run is still pending")
            time.sleep(interval)

    def get_evaluation_report(
        self, workspace_id: Identifier, kb_id: Identifier, report_id: Identifier
    ) -> Report:
        return cast(
            Report,
            self._session.call(
                "get_evaluation_report",
                {**self._kb(workspace_id, kb_id), "report_id": _uuid(report_id)},
            ),
        )

    @staticmethod
    def _kb(workspace_id: Identifier, kb_id: Identifier) -> dict[str, str]:
        return {"workspace_id": _uuid(workspace_id), "kb_id": _uuid(kb_id)}


def _search(
    query: str,
    top_k: int | None,
    ranking_mode: RankingMode | None,
    strategy: RetrievalStrategy | None,
    query_rewrite: QueryRewrite | None,
    filters: MetadataFilters | None,
) -> dict[str, Any]:
    return _drop_none(
        {
            "query": query,
            "top_k": top_k,
            "ranking_mode": ranking_mode,
            "strategy": strategy,
            "query_rewrite": query_rewrite,
            "filters": filters,
        }
    )


class ProvisioningClient:
    """Client for a SaaS backend holding a provisioning credential.

    Keep this credential on the server side: it creates workspaces and issues
    their bootstrap service keys.
    """

    def __init__(
        self,
        base_url: str,
        credential: str,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._session = _Session(base_url, credential, timeout, transport)

    def __repr__(self) -> str:
        return "ProvisioningClient()"

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._session.close()

    def put_workspace(
        self,
        external_ref: str,
        name: str,
        service_account: CreateServiceAccount,
        *,
        initial_admin_user_id: Identifier | None = None,
    ) -> ProvisionedWorkspace:
        """Create, or return unchanged, the workspace for an external reference."""
        return cast(
            ProvisionedWorkspace,
            self._session.call(
                "put_provisioned_workspace",
                {"external_ref": _ref(external_ref)},
                json=_drop_none(
                    {
                        "name": name,
                        "service_account": service_account,
                        "initial_admin_user_id": _uuid(initial_admin_user_id)
                        if initial_admin_user_id is not None
                        else None,
                    }
                ),
            ),
        )

    def issue_bootstrap_key(
        self,
        external_ref: str,
        scopes: list[ServiceScope],
        *,
        expires_in_days: int | None = None,
    ) -> IssuedServiceKey:
        """Issue a service key. The plaintext api_key is returned only once."""
        return cast(
            IssuedServiceKey,
            self._session.call(
                "issue_bootstrap_key",
                {"external_ref": _ref(external_ref)},
                json=_drop_none({"scopes": scopes, "expires_in_days": expires_in_days}),
            ),
        )

    def revoke_bootstrap_key(self, external_ref: str, key_id: Identifier) -> None:
        self._session.call(
            "revoke_bootstrap_key",
            {"external_ref": _ref(external_ref), "key_id": _uuid(key_id)},
        )


def _ref(external_ref: str) -> str:
    if not external_ref:
        raise ValueError("An external reference is required")
    return quote(external_ref, safe="")
