import json
import time
from uuid import uuid4

import httpx
import pytest

from knowledge_engine_client import (
    APIError,
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    KnowledgeEngine,
    NotFoundError,
    PermissionDeniedError,
    ProvisioningClient,
    RateLimitError,
    ServiceUnavailableError,
    TransportError,
)

KEY = "ke_live_secret-value"
WS = str(uuid4())
KB = str(uuid4())


class Recorder:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.replies: list[httpx.Response] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.replies.pop(0) if self.replies else httpx.Response(200, json={})

    @property
    def last(self) -> httpx.Request:
        return self.requests[-1]


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def engine(recorder: Recorder) -> KnowledgeEngine:
    return KnowledgeEngine(
        "https://ke.example.test/base/", KEY, transport=httpx.MockTransport(recorder)
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://ke.example.test",
        "ftp://ke.example.test",
        "https://user:pass@ke.example.test",
        "https://ke.example.test?x=1",
        "https://ke.example.test#frag",
        "https:///nohost",
    ],
)
def test_rejects_insecure_or_ambiguous_base_urls(url: str) -> None:
    with pytest.raises(ValueError):
        KnowledgeEngine(url, KEY)


def test_allows_loopback_http_and_requires_a_credential() -> None:
    KnowledgeEngine("http://127.0.0.1:8000", KEY).close()
    KnowledgeEngine("http://localhost:8000", KEY).close()
    with pytest.raises(ValueError):
        KnowledgeEngine("https://ke.example.test", "")


def test_sends_bearer_key_under_base_path_and_hides_it(
    engine: KnowledgeEngine, recorder: Recorder
) -> None:
    recorder.replies.append(
        httpx.Response(
            200, json={"type": "service_account", "id": "a", "workspace_id": WS}
        )
    )
    assert engine.me()["id"] == "a"
    assert recorder.last.url == "https://ke.example.test/base/v1/me"
    assert recorder.last.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in repr(engine)


def test_redirects_are_not_followed(
    engine: KnowledgeEngine, recorder: Recorder
) -> None:
    recorder.replies.append(
        httpx.Response(307, headers={"location": "https://elsewhere.test/v1/me"})
    )
    with pytest.raises(APIError) as error:
        engine.me()
    assert error.value.status_code == 307
    assert len(recorder.requests) == 1


def test_retrieve_sends_only_the_supplied_options(
    engine: KnowledgeEngine, recorder: Recorder
) -> None:
    engine.retrieve(WS, KB, "What is new?")
    assert recorder.last.method == "POST"
    assert recorder.last.url.path == (
        f"/base/v1/workspaces/{WS}/knowledge-bases/{KB}/retrieve"
    )
    assert json.loads(recorder.last.content) == {"query": "What is new?"}

    document = str(uuid4())
    engine.generate_answer(
        WS,
        KB,
        "Summarize",
        top_k=3,
        strategy="hybrid",
        filters={"document_ids": [document]},
    )
    assert recorder.last.url.path.endswith("/generate")
    assert json.loads(recorder.last.content) == {
        "query": "Summarize",
        "top_k": 3,
        "strategy": "hybrid",
        "filters": {"document_ids": [document]},
    }


def test_upload_is_multipart_with_an_idempotency_key(
    engine: KnowledgeEngine, recorder: Recorder
) -> None:
    recorder.replies.append(
        httpx.Response(202, json={"document_id": "d", "job_id": "j"})
    )
    queued = engine.upload_document(
        WS, KB, "guide.txt", b"hello", idempotency_key="upload-1"
    )
    assert queued == {"document_id": "d", "job_id": "j"}
    request = recorder.last
    assert request.headers["idempotency-key"] == "upload-1"
    assert request.headers["content-type"].startswith("multipart/form-data")
    assert b'filename="guide.txt"' in request.content and b"hello" in request.content

    engine.upload_document(WS, KB, "guide.txt", b"hello")
    assert len(recorder.last.headers["idempotency-key"]) == 36


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, InvalidRequestError),
        (401, AuthenticationError),
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (409, ConflictError),
        (413, InvalidRequestError),
        (422, InvalidRequestError),
        (503, ServiceUnavailableError),
        (500, APIError),
    ],
)
def test_maps_status_codes_to_errors(
    engine: KnowledgeEngine,
    recorder: Recorder,
    status: int,
    error: type[APIError],
) -> None:
    recorder.replies.append(httpx.Response(status, json={"detail": "Nope"}))
    with pytest.raises(error) as raised:
        engine.get_workspace(WS)
    assert type(raised.value) is error
    assert raised.value.status_code == status and raised.value.detail == "Nope"
    assert KEY not in str(raised.value)


@pytest.mark.parametrize(
    ("header", "seconds"), [("17", 17), ("soon", None), (None, None)]
)
def test_rate_limits_expose_retry_after(
    engine: KnowledgeEngine,
    recorder: Recorder,
    header: str | None,
    seconds: int | None,
) -> None:
    headers = {"Retry-After": header} if header is not None else {}
    recorder.replies.append(
        httpx.Response(429, json={"detail": "Rate limit exceeded"}, headers=headers)
    )
    with pytest.raises(RateLimitError) as raised:
        engine.retrieve(WS, KB, "question")
    assert raised.value.status_code == 429
    assert raised.value.retry_after == seconds


def test_error_without_json_body_uses_the_reason(
    engine: KnowledgeEngine, recorder: Recorder
) -> None:
    recorder.replies.append(httpx.Response(502, content=b"<html>bad gateway"))
    with pytest.raises(APIError) as raised:
        engine.get_workspace(WS)
    assert raised.value.detail == "Bad Gateway"


def test_transport_failures_do_not_leak_details() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.headers['authorization']}")

    engine = KnowledgeEngine(
        "https://ke.example.test", KEY, transport=httpx.MockTransport(fail)
    )
    with pytest.raises(TransportError) as raised:
        engine.me()
    assert str(raised.value) == "ConnectError"
    assert raised.value.__cause__ is None


@pytest.mark.parametrize("bad", ["../admin", "not-a-uuid", f"{WS}/x"])
def test_ids_are_validated_before_any_request(
    engine: KnowledgeEngine, recorder: Recorder, bad: str
) -> None:
    with pytest.raises(ValueError):
        engine.get_knowledge_base(WS, bad)
    assert recorder.requests == []


def test_iterators_follow_the_cursor(
    engine: KnowledgeEngine, recorder: Recorder
) -> None:
    cursor = str(uuid4())
    recorder.replies += [
        httpx.Response(200, json={"items": [{"id": "1"}], "next_cursor": cursor}),
        httpx.Response(200, json={"items": [{"id": "2"}], "next_cursor": None}),
    ]
    items = list(engine.iter_documents(WS, KB, page_size=1))
    assert [item["id"] for item in items] == ["1", "2"]
    assert [dict(request.url.params) for request in recorder.requests] == [
        {"limit": "1"},
        {"limit": "1", "after": cursor},
    ]


def test_wait_for_job_polls_until_terminal(
    engine: KnowledgeEngine, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    recorder.replies += [
        httpx.Response(200, json={"status": "queued"}),
        httpx.Response(200, json={"status": "running"}),
        httpx.Response(200, json={"status": "failed", "error_code": "invalid"}),
    ]
    job = engine.wait_for_job(WS, KB, uuid4(), interval=0.5)
    assert job["status"] == "failed" and sleeps == [0.5, 0.5]


def test_wait_for_job_times_out(
    engine: KnowledgeEngine, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter([0.0, 0.0, 1.0, 2.0])
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    recorder.replies += [httpx.Response(200, json={"status": "queued"})] * 3
    with pytest.raises(TimeoutError):
        engine.wait_for_job(WS, KB, uuid4(), timeout=2.0, interval=1.0)


def test_evaluation_runs_queue_and_wait(
    engine: KnowledgeEngine, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    run = str(uuid4())
    recorder.replies += [
        httpx.Response(202, json={"id": run, "status": "queued"}),
        httpx.Response(200, json={"id": run, "status": "running"}),
        httpx.Response(200, json={"id": run, "status": "succeeded"}),
    ]
    queued = engine.create_evaluation_run(WS, KB, uuid4(), 2, [{"kind": "retrieval"}])
    assert recorder.last.method == "POST"
    assert recorder.last.url.path.endswith(f"/knowledge-bases/{KB}/evaluation-runs")
    finished = engine.wait_for_evaluation_run(WS, KB, queued["id"], interval=0.5)
    assert finished["status"] == "succeeded" and sleeps == [0.5]
    assert recorder.last.url.path.endswith(f"/evaluation-runs/{run}")


def test_wait_for_evaluation_run_times_out(
    engine: KnowledgeEngine, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter([0.0, 0.0, 2.0])
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    recorder.replies += [httpx.Response(200, json={"status": "queued"})] * 2
    with pytest.raises(TimeoutError):
        engine.wait_for_evaluation_run(WS, KB, uuid4(), timeout=3.0, interval=2.0)


def test_delete_returns_none_on_204(
    engine: KnowledgeEngine, recorder: Recorder
) -> None:
    recorder.replies.append(httpx.Response(204))
    engine.delete_knowledge_base(WS, KB)
    assert recorder.last.method == "DELETE"


def test_provisioning_quotes_external_refs(recorder: Recorder) -> None:
    provisioning = ProvisioningClient(
        "https://ke.example.test",
        "prov-secret",
        transport=httpx.MockTransport(recorder),
    )
    recorder.replies.append(httpx.Response(201, json={"workspace_id": WS}))
    provisioning.put_workspace(
        "tenant:42",
        "Acme",
        {"name": "Acme backend", "allowed_scopes": ["retrieval:query"]},
    )
    assert recorder.last.method == "PUT"
    assert recorder.last.url.raw_path == b"/v1/admin/provisioned-workspaces/tenant%3A42"
    assert json.loads(recorder.last.content) == {
        "name": "Acme",
        "service_account": {
            "name": "Acme backend",
            "allowed_scopes": ["retrieval:query"],
        },
    }
    provisioning.issue_bootstrap_key("tenant:42", ["retrieval:query"])
    assert json.loads(recorder.last.content) == {"scopes": ["retrieval:query"]}
    assert "prov-secret" not in repr(provisioning)
    with pytest.raises(ValueError):
        provisioning.revoke_bootstrap_key("", uuid4())


def test_context_manager_closes_the_connection_pool(recorder: Recorder) -> None:
    with KnowledgeEngine(
        "https://ke.example.test", KEY, transport=httpx.MockTransport(recorder)
    ) as engine:
        engine.me()
    with pytest.raises(RuntimeError):
        engine.me()
