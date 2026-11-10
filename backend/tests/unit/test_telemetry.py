"""Log format, pseudonymous patients, start-up record and exporter settings (application/telemetry.py)."""
import json
import logging

import psycopg
import pytest
from opentelemetry import trace
from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior, UsageLimitExceeded

from adapters.store.ingestion_adapter import database_error
from agent.map_agent import failure_class
from application import telemetry
from application.settings import check_telemetry_env
from domains.observability import ErrorClass, log_event, record_failure, sanitize
from domains.retrieval.errors import (
    ConfigurationError,
    DatabaseConnectionError,
    DatabaseUnavailableError,
)

SECRET = "test-session-secret-of-at-least-32-chars"


def formatted(record: logging.LogRecord, project: str | None = None) -> dict:
    return json.loads(telemetry.JsonFormatter(project=project).format(record))


def test_an_event_is_one_json_object_with_its_fields_as_keys(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        log_event(logging.getLogger("map.test"), logging.INFO, "thing_done", "Thing done", count=3)

    entry = formatted(caplog.records[0])
    assert entry["severity"] == "INFO" and entry["component"] == "map.test"
    assert entry["event"] == "thing_done" and entry["message"] == "Thing done" and entry["count"] == 3
    assert "trace_id" not in entry   # outside a span there is no trace to name


def test_a_line_inside_a_span_names_its_trace_for_cloud_logging(caplog: pytest.LogCaptureFixture) -> None:
    tracer = trace.get_tracer("test")
    with caplog.at_level(logging.INFO), tracer.start_as_current_span("request") as span:
        logging.getLogger("map.test").info("inside")
        trace_id = format(span.get_span_context().trace_id, "032x")
        entry = formatted(caplog.records[0], project="ac215-map")

    assert entry["trace_id"] == trace_id
    assert entry["logging.googleapis.com/trace"] == f"projects/ac215-map/traces/{trace_id}"
    assert entry["logging.googleapis.com/spanId"] == entry["span_id"]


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


def test_lines_sent_to_the_local_viewer_follow_the_same_privacy_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

    monkeypatch.setenv("SESSION_SECRET", SECRET)
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    handler = telemetry.otlp_log_handler(provider)
    component = logging.getLogger("map.test.otlp")
    component.addHandler(handler)
    try:
        ref = telemetry.bind_patient("patient-123")
        component.warning("GET http://hapi/fhir/Observation?patient=patient-123 failed")
        try:
            raise RuntimeError("no route to postgresql://ehr_app:hunter2@10.0.0.3/ehr_db for patient-123")
        except RuntimeError as error:
            record_failure(ErrorClass.INTERNAL, level="request", component="map.test.otlp", error=error)
    finally:
        component.removeHandler(handler)

    exported = [getattr(item, "log_record", item) for item in exporter.get_finished_logs()]
    assert len(exported) == 2
    text = json.dumps([[str(r.body), dict(r.attributes or {})] for r in exported], default=str)
    for private in ("patient-123", "hunter2", "ehr_app"):
        assert private not in text
    assert ref in text
    assert json.loads(str(exported[1].body))["event"] == "request_failed"
    assert exported[1].attributes["event"] == "request_failed"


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


@pytest.mark.parametrize("env", [
    {"OTEL_TRACES_EXPORTER": "jaeger"},
    {"OTEL_TRACES_EXPORTER": "gcp_trace"},             # no GOOGLE_CLOUD_PROJECT
    {"OTEL_TRACES_EXPORTER": "otlp"},                  # no endpoint
    {"OTEL_LOGS_EXPORTER": "otlp"},                    # no endpoint
    {"OTEL_LOGS_EXPORTER": "gcp"},
])
def test_an_exporter_setting_that_cannot_work_stops_the_start(env: dict[str, str]) -> None:
    with pytest.raises(ConfigurationError):
        check_telemetry_env(env)


@pytest.mark.parametrize("env", [
    {},
    {"OTEL_TRACES_EXPORTER": "gcp_trace", "GOOGLE_CLOUD_PROJECT": "ac215-map"},
    {"OTEL_TRACES_EXPORTER": "otlp", "OTEL_LOGS_EXPORTER": "otlp", "OTEL_EXPORTER_OTLP_ENDPOINT": "http://x:4318"},
])
def test_valid_exporter_settings_pass(env: dict[str, str]) -> None:
    check_telemetry_env(env)


@pytest.mark.parametrize(("error", "expected"), [
    (ModelHTTPError(429, "gemini", body="RESOURCE_EXHAUSTED"), ErrorClass.MODEL_QUOTA),
    (ModelHTTPError(500, "gemini"), ErrorClass.MODEL_ERROR),
    (UnexpectedModelBehavior("bad tool call"), ErrorClass.MODEL_ERROR),
    (UsageLimitExceeded("request_limit of 50"), ErrorClass.STEP_LIMIT),
    (DatabaseConnectionError("down"), ErrorClass.POSTGRES_UNAVAILABLE),
    (DatabaseUnavailableError("query failed"), ErrorClass.DATABASE_ERROR),
    (RuntimeError("anything else"), ErrorClass.INTERNAL),
])
def test_each_agent_failure_gets_one_class(error: Exception, expected: ErrorClass) -> None:
    assert failure_class(error) is expected


def test_no_connection_and_a_failed_query_are_different_classes() -> None:
    assert database_error(psycopg.OperationalError("connection refused")).error_class is ErrorClass.POSTGRES_UNAVAILABLE
    assert database_error(psycopg.errors.QueryCanceled("timeout")).error_class is ErrorClass.DATABASE_ERROR


def test_a_failure_marks_its_span_and_logs_sanitized_details(spans, caplog: pytest.LogCaptureFixture) -> None:
    tracer = trace.get_tracer("test")
    with caplog.at_level(logging.WARNING), tracer.start_as_current_span("tool"):
        record_failure(ErrorClass.HAPI_UNAVAILABLE, level="tool", component="map.test",
                       error=TimeoutError("GET http://hapi/fhir/Observation?patient=p-1 timed out"))

    [span] = spans.get_finished_spans()
    assert span.attributes["map.error_class"] == "hapi_unavailable"
    assert span.status.status_code is trace.StatusCode.ERROR
    entry = formatted(caplog.records[0])
    assert entry["event"] == "tool_failed" and entry["error_class"] == "hapi_unavailable"
    assert entry["severity"] == "WARNING" and "patient=p-1" not in entry["details"]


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
