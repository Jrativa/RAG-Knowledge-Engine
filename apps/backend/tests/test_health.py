from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from knowledge_engine import main


def test_liveness_does_not_check_database(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_check(_engine: Engine) -> bool:
        pytest.fail("Liveness touched the database")

    monkeypatch.setenv("KE_DB_PASSWORD", "test-password")
    monkeypatch.setattr(main, "database_is_ready", unexpected_check)

    with TestClient(main.create_app()) as client:
        response = client.get("/health/live")

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert (
            "503"
            in client.get("/openapi.json").json()["paths"]["/health/ready"]["get"][
                "responses"
            ]
        )


def test_readiness_recovers_and_redacts_connection_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def check_database(_engine: Engine) -> bool:
        outcome = next(outcomes)
        if isinstance(outcome, OperationalError):
            raise outcome
        return outcome

    connection_failure = OperationalError(
        None, None, OSError("credential-should-not-be-logged")
    )
    outcomes: Iterator[OperationalError | bool] = iter(
        [connection_failure, False, True]
    )
    monkeypatch.setenv("KE_DB_PASSWORD", "test-password")
    monkeypatch.setattr(main, "database_is_ready", check_database)

    with TestClient(main.create_app()) as client:
        failed = client.get("/health/ready")
        missing_prerequisites = client.get("/health/ready")
        ready = client.get("/health/ready")

    assert failed.status_code == missing_prerequisites.status_code == 503
    assert failed.json() == missing_prerequisites.json() == {"status": "unavailable"}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ok"}
    logs = capsys.readouterr().err
    assert "Database readiness check failed" in logs
    assert "credential-should-not-be-logged" not in logs
