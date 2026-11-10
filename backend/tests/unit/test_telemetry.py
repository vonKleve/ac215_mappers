"""Log format, pseudonymous patients, start-up record and exporter settings (application/telemetry.py)."""
import json
import logging

import pytest

from application import telemetry
from domains.observability import log_event, sanitize

SECRET = "test-session-secret-of-at-least-32-chars"


def formatted(record: logging.LogRecord) -> dict:
    return json.loads(telemetry.JsonFormatter().format(record))


def test_an_event_is_one_json_object_with_its_fields_as_keys(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        log_event(logging.getLogger("map.test"), logging.INFO, "thing_done", "Thing done", count=3)

    entry = formatted(caplog.records[0])
    assert entry["severity"] == "INFO" and entry["component"] == "map.test"
    assert entry["event"] == "thing_done" and entry["message"] == "Thing done" and entry["count"] == 3


def test_the_patient_appears_only_as_a_pseudonym(monkeypatch: pytest.MonkeyPatch,
                                                  caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    ref = telemetry.bind_patient("patient-123")
    with caplog.at_level(logging.INFO):
        logging.getLogger("httpx").warning("GET http://hapi/fhir/Observation?patient=patient-123")

    line = telemetry.JsonFormatter().format(caplog.records[0])
    assert "patient-123" not in line and ref in line
    assert ref == telemetry.patient_ref("patient-123") != telemetry.patient_ref("patient-456")
    assert telemetry.patient_ref("patient-123", secret="another-secret") != ref


def test_sanitize_drops_credentials_and_query_strings() -> None:
    text = "postgresql://ehr_app:hunter2@10.0.0.3/ehr_db and http://hapi/fhir/Observation?patient=p-1"
    clean = sanitize(text)
    assert "hunter2" not in clean and "patient=p-1" not in clean
    assert "10.0.0.3/ehr_db" in clean and "http://hapi/fhir/Observation" in clean


def test_the_start_up_record_has_the_configuration_but_no_secret(caplog: pytest.LogCaptureFixture) -> None:
    env = {
        "DATABASE_URL": "postgresql://ehr_app:db-password@10.20.0.3:5432/ehr_db",
        "FHIR_SERVER_URL": "http://10.10.0.2:8080/fhir", "EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2",
        "MODEL_CACHE_DIR": "/models", "RAG_DATASET_ID": "demo", "RAG_INDEX_VERSION": "unrecorded",
        "RAG_EMBEDDING_REVISION": "unrecorded", "RAG_EMBEDDING_DIMENSION": "384", "RAG_TOP_K": "5",
        "RAG_MIN_SCORE": "0.0", "RAG_CONTEXT_CHAR_BUDGET": "20000",
        "SESSION_SECRET": SECRET, "GEMINI_API_KEY": "gemini-key",
    }
    with caplog.at_level(logging.INFO):
        telemetry.log_service_started("map-app", {"language_model": "google:gemini"}, env=env)

    line = telemetry.JsonFormatter().format(caplog.records[-1])
    entry = json.loads(line)
    assert entry["event"] == "service_started"
    assert entry["database"] == "10.20.0.3:5432/ehr_db" and entry["dataset"] == "demo"
    assert entry["language_model"] == "google:gemini" and entry["context_char_budget"] == 20000
    for secret in ("db-password", "ehr_app", SECRET, "gemini-key"):
        assert secret not in line


def test_uvicorn_writes_no_access_log_and_its_other_lines_are_json() -> None:
    # main.py configures logging on import. uvicorn writes access lines whenever this logger has
    # a handler, its parents' included, and would log every health check
    import main  # noqa: F401
    access = logging.getLogger("uvicorn.access")
    # pytest attaches its own capture handlers to loggers that don't propagate; ignore those
    assert not access.propagate
    assert [h for h in access.handlers if not type(h).__module__.startswith("_pytest")] == []
    assert logging.getLogger("uvicorn.error").propagate
    assert any(isinstance(h.formatter, telemetry.JsonFormatter) for h in logging.getLogger().handlers)
