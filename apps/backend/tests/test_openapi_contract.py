import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from pydantic import SecretStr

from knowledge_engine.core.config import DatabaseSettings
from knowledge_engine.core.openapi import API_VERSION, operation_id, render
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.main import create_app

CONTRACT = Path(__file__).parents[3] / "docs" / "api" / "openapi.json"
_METHODS = {"get", "put", "post", "patch", "delete"}


@pytest.fixture(scope="module")
def app() -> FastAPI:
    return create_app(
        DatabaseSettings(password=SecretStr("unused")),
        AuthSettings(
            issuer="https://issuer.invalid/",
            audience="knowledge-engine",
            jwks_url="https://issuer.invalid/jwks",
        ),
    )


def _operations(spec: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (method, path, operation)
        for path, item in spec["paths"].items()
        for method, operation in item.items()
        if method in _METHODS
    ]


def test_committed_contract_matches_the_application(app: FastAPI) -> None:
    assert CONTRACT.read_text() == render(app), (
        "docs/api/openapi.json is out of date: run make openapi and review "
        "the diff against docs/api/versioning.md"
    )


def test_contract_operations_are_named_versioned_and_secured(app: FastAPI) -> None:
    spec = app.openapi()
    assert spec["info"]["version"] == API_VERSION
    operations = _operations(spec)
    ids = [operation["operationId"] for _, _, operation in operations]
    assert not [name for name, count in Counter(ids).items() if count > 1]
    assert all(name.isidentifier() and name.islower() for name in ids)
    for _, path, operation in operations:
        if path.startswith("/health/"):
            assert "security" not in operation
            continue
        assert path.startswith("/v1/")
        schemes = {name for entry in operation["security"] for name in entry}
        expected = (
            {"ProvisioningBearer"} if path.startswith("/v1/admin/") else {"HTTPBearer"}
        )
        assert schemes == expected, path


def test_unnamed_routes_fail_app_creation() -> None:
    router = APIRouter(tags=["documents"])

    @router.get("/v1/unlisted")
    def unlisted() -> None:
        return None

    app = FastAPI(generate_unique_id_function=operation_id)
    with pytest.raises(LookupError, match="unlisted"):
        app.include_router(router)
        app.openapi()


def test_export_check_reports_drift(tmp_path: Path) -> None:
    stale = tmp_path / "openapi.json"
    stale.write_text(json.dumps({"openapi": "3.1.0"}))
    from knowledge_engine.core import openapi

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.argv", ["openapi", str(stale), "--check"])
        assert openapi.main() == 1
        patch.setattr("sys.argv", ["openapi", str(stale)])
        assert openapi.main() == 0
        patch.setattr("sys.argv", ["openapi", str(stale), "--check"])
        assert openapi.main() == 0
    assert stale.read_text() == CONTRACT.read_text()
