import pytest
from pydantic import ValidationError

from knowledge_engine.core.config import DatabaseSettings


def test_builds_database_url_with_escaped_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KE_DB_PASSWORD", "test:/@password")
    monkeypatch.setenv("KE_DB_PORT", "55432")

    settings = DatabaseSettings()

    assert settings.url().password == "test:/@password"
    assert settings.url().port == 55432
    assert "test:/@password" not in str(settings)
    assert "test:/@password" not in str(settings.url())


def test_rejects_missing_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KE_DB_PASSWORD", raising=False)

    with pytest.raises(ValidationError, match="password"):
        DatabaseSettings()


def test_validation_errors_omit_input(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KE_DB_PASSWORD", "database-secret")
    monkeypatch.setenv("KE_DB_PORT", "invalid-port")

    with pytest.raises(ValidationError) as raised:
        DatabaseSettings()

    assert "port" in str(raised.value)
    assert "database-secret" not in str(raised.value)
    assert "invalid-port" not in str(raised.value)
