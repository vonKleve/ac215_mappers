import pytest
from fastapi.testclient import TestClient

from application.settings import GEMINI_KEY_ENV, RAG_ENV
from domains.retrieval.errors import ConfigurationError
from main import app


def test_health_answers_200_without_calling_anything() -> None:
    # No database, HAPI or Gemini in the test run: the endpoint must not need them
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_app_refuses_to_start_when_a_variable_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in {*RAG_ENV, "FHIR_SERVER_URL", *GEMINI_KEY_ENV}:
        monkeypatch.setenv(name, "set")
    monkeypatch.delenv("DATABASE_URL")

    with pytest.raises(ConfigurationError, match="DATABASE_URL"):
        with TestClient(app):   # entering the client runs the start-up check
            pass


def test_app_starts_when_every_variable_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in {*RAG_ENV, "FHIR_SERVER_URL", "GEMINI_API_KEY"}:
        monkeypatch.setenv(name, "set")

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
