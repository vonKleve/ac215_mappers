import pytest
from fastapi.testclient import TestClient

from application.settings import GEMINI_KEY_ENV, RAG_ENV
from domains.retrieval.errors import ConfigurationError
from main import app

SESSION_SECRET = "test-session-secret-of-at-least-32-chars"
LANGUAGE_MODEL = "google:gemini-3.1-flash-lite"


def test_health_answers_200_without_calling_anything() -> None:
    # No database, HAPI or Gemini in the test run: the endpoint must not need them
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_app_refuses_to_start_when_a_variable_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in {*RAG_ENV, "FHIR_SERVER_URL", *GEMINI_KEY_ENV}:
        monkeypatch.setenv(name, "set")
    monkeypatch.setenv("SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("LANGUAGE_MODEL", LANGUAGE_MODEL)
    monkeypatch.delenv("DATABASE_URL")

    with pytest.raises(ConfigurationError, match="DATABASE_URL"):
        with TestClient(app):   # entering the client runs the start-up check
            pass


def test_app_refuses_to_start_with_a_short_session_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in {*RAG_ENV, "FHIR_SERVER_URL", "GEMINI_API_KEY"}:
        monkeypatch.setenv(name, "set")
    monkeypatch.setenv("SESSION_SECRET", "too-short")
    monkeypatch.setenv("LANGUAGE_MODEL", LANGUAGE_MODEL)

    with pytest.raises(ConfigurationError, match="SESSION_SECRET"):
        with TestClient(app):
            pass


def test_app_starts_when_every_variable_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in {*RAG_ENV, "FHIR_SERVER_URL", "GEMINI_API_KEY"}:
        monkeypatch.setenv(name, "set")
    monkeypatch.setenv("SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("LANGUAGE_MODEL", LANGUAGE_MODEL)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200


@pytest.mark.parametrize(("method", "path"), [("GET", "/api/v1/agent/patients"), ("POST", "/api/v1/agent/ask")])
def test_the_old_agent_routes_are_gone(method: str, path: str) -> None:
    # They took the patient from the request; /auth and /me replace them
    assert TestClient(app).request(method, path, json={}).status_code == 404


def test_the_docs_offer_the_session_header() -> None:
    # /docs shows an Authorize box for it
    schemes = app.openapi()["components"]["securitySchemes"]

    assert {"type": "apiKey", "in": "header", "name": "X-MAP-Session"}.items() <= schemes["APIKeyHeader"].items()
