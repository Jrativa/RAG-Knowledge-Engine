"""Check the client against the committed OpenAPI contract."""

import json
from pathlib import Path
from typing import Any, get_type_hints
from uuid import uuid4

import httpx
import pytest

from knowledge_engine_client import KnowledgeEngine, ProvisioningClient, types
from knowledge_engine_client.client import ROUTES

CONTRACT = Path(__file__).parents[3] / "docs" / "api" / "openapi.json"
SPEC: dict[str, Any] = json.loads(CONTRACT.read_text())
SCHEMAS: dict[str, Any] = SPEC["components"]["schemas"]
OPERATIONS = {
    operation["operationId"]: (method.upper(), path, operation)
    for path, item in SPEC["paths"].items()
    for method, operation in item.items()
}

# Client shapes and the contract schema each one mirrors.
SHAPES = {
    types.HumanProfile: "HumanProfile",
    types.ServiceProfile: "ServiceProfile",
    types.Workspace: "Workspace",
    types.IndexingSettings: "IndexingSettings",
    types.RetrievalSettings: "RetrievalSettings",
    types.KnowledgeBase: "KnowledgeBase",
    types.KnowledgeBasePage: "KnowledgeBasePage",
    types.QueuedIngestion: "QueuedIngestion",
    types.Document: "Document",
    types.DocumentPage: "DocumentPage",
    types.IngestionJob: "IngestionJob",
    types.MetadataFilters: "FiltersInput",
    types.ModelIdentity: "ModelIdentity",
    types.Citation: "Citation",
    types.SearchHit: "SearchHit",
    types.RetrievalResult: "RetrievalResult",
    types.GeneratedAnswer: "GeneratedAnswer",
    types.Report: "Report",
    types.EvaluationRun: "EvaluationRun",
    types.CreateServiceAccount: "CreateServiceAccount",
    types.ProvisionedWorkspace: "ProvisionedWorkspace",
    types.ServiceKey: "ServiceKey",
    types.IssuedServiceKey: "IssuedServiceKey",
}
ENUMS = {
    types.ServiceScope: "ServiceScope",
    types.RankingMode: "RankingMode",
    types.RetrievalStrategy: "RetrievalStrategy",
    types.QueryRewrite: "QueryRewrite",
    types.ChunkUnit: "ChunkUnit",
    types.ContentType: "ContentType",
    types.RunStatus: "RunStatus",
    types.RunError: "RunError",
}


@pytest.mark.parametrize("operation", sorted(ROUTES))
def test_routes_match_the_contract(operation: str) -> None:
    method, path, _ = OPERATIONS[operation]
    assert ROUTES[operation] == (method, path)


@pytest.mark.parametrize("shape", list(SHAPES), ids=lambda shape: shape.__name__)
def test_shapes_match_contract_schemas(shape: Any) -> None:
    schema = SCHEMAS[SHAPES[shape]]
    assert set(get_type_hints(shape)) == set(schema["properties"])
    if shape.__total__:
        assert shape.__required_keys__ == set(schema.get("required", []))


@pytest.mark.parametrize("alias", list(ENUMS), ids=lambda alias: ENUMS[alias])
def test_enums_match_contract(alias: Any) -> None:
    assert set(alias.__args__) == set(SCHEMAS[ENUMS[alias]]["enum"])


def _request_properties(operation: str) -> set[str]:
    content = OPERATIONS[operation][2]["requestBody"]["content"]
    schema = content["application/json"]["schema"]
    return set(SCHEMAS[schema["$ref"].rsplit("/", 1)[-1]]["properties"])


def test_request_bodies_only_use_contract_fields() -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    def record(request: httpx.Request) -> httpx.Response:
        for operation, (method, template) in ROUTES.items():
            if request.method == method and _matches(template, request.url.path):
                sent.append((operation, json.loads(request.content)))
                break
        else:
            pytest.fail(f"Unexpected request {request.method} {request.url.path}")
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(record)
    ws, kb = uuid4(), uuid4()
    engine = KnowledgeEngine("https://ke.example.test", "key", transport=transport)
    everything: dict[str, Any] = {
        "top_k": 2,
        "ranking_mode": "reranked",
        "strategy": "hybrid",
        "query_rewrite": "none",
        "filters": {"content_type": "text/plain"},
    }
    engine.retrieve(ws, kb, "q", **everything)
    engine.generate_answer(ws, kb, "q", **everything)
    engine.create_knowledge_base(
        ws,
        "Guide",
        {
            "embedding_model_id": "m",
            "embedding_model_revision": "r",
            "embedding_dimensions": 4,
            "chunk_size": 10,
            "chunk_overlap": 0,
            "chunk_unit": "characters",
        },
        description="d",
        retrieval_config={"top_k": 5},
    )
    engine.run_evaluation(ws, kb, uuid4(), 1, [{"kind": "retrieval"}])
    engine.create_evaluation_run(ws, kb, uuid4(), 1, [{"kind": "retrieval"}])
    provisioning = ProvisioningClient(
        "https://ke.example.test", "prov", transport=transport
    )
    provisioning.put_workspace(
        "ref",
        "Acme",
        {"name": "svc", "allowed_scopes": ["workspace:read"]},
        initial_admin_user_id=uuid4(),
    )
    provisioning.issue_bootstrap_key("ref", ["workspace:read"], expires_in_days=7)

    assert len(sent) == 7
    for operation, body in sent:
        assert set(body) <= _request_properties(operation), operation
        # Every optional argument was supplied, so every field must be sent.
        assert set(body) == _request_properties(operation), operation


def _matches(template: str, path: str) -> bool:
    expected = template.split("/")
    actual = path.split("/")
    return len(expected) == len(actual) and all(
        part.startswith("{") or part == value
        for part, value in zip(expected, actual, strict=True)
    )
