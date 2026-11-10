"""What one request leaves behind: a trace from the request to the tools, log lines with its
trace ID, safe errors, and nothing private (api/observability.py, application/telemetry.py).

Gemini is replaced by pydantic-ai's TestModel, the record search by a fake.
"""
import importlib
import io
import json
import logging
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai.exceptions import ModelHTTPError, UsageLimitExceeded
from pydantic_ai.models.test import TestModel

from api.dependencies import get_conversational_agent, get_record_retriever
from application import records, sessions, telemetry
from domains.retrieval.errors import DatabaseConnectionError
from domains.retrieval.models import EvidenceItem, QueryMetadata, RetrievalResult
from main import app

map_agent_module = importlib.import_module("agent.map_agent")

SESSION_SECRET = "test-session-secret-of-at-least-32-chars"
PATIENT = "patient-b"
# Words that must never reach a span or a log line
QUESTION = "Was my QUESTION-MARKER cholesterol high?"
RECORD_TEXT = "laboratory on 2024-01-02: EVIDENCE-MARKER LDL = 120 mg/dL"
ANSWER = "Your ANSWER-MARKER LDL was 120 mg/dL [Observation/obs-1]."
PRIVATE = ("QUESTION-MARKER", "EVIDENCE-MARKER", "ANSWER-MARKER", PATIENT)


def evidence(question: str, patient_id: str, top_k: int) -> RetrievalResult:
    item = EvidenceItem(
        evidence_id="ds:unrecorded:obs-1", patient_id=patient_id, resource_type="Observation",
        resource_id="obs-1", chunk_id="obs-1", text=RECORD_TEXT, source_reference="Observation/obs-1",
        similarity_score=0.8, dataset_id="ds", index_version="unrecorded",
        metadata={"source_references": ["Observation/obs-1"]},
    )
    metadata = QueryMetadata(patient_id=patient_id, retrieval_count=1, dataset_id="ds",
                             index_version="unrecorded", embedding_model_id="m", embedding_revision="r")
    return RetrievalResult(evidence=[item], query_metadata=metadata)


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., TestClient]]:
    monkeypatch.setenv("SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setattr(map_agent_module.map_agent, "model",
                        TestModel(call_tools=["search_patient_records"], custom_output_text=ANSWER))
    app.dependency_overrides[get_record_retriever] = lambda: evidence

    def signed_in() -> TestClient:
        token, _ = sessions.issue("patient", PATIENT)
        return TestClient(app, headers={"X-MAP-Session": token})

    try:
        yield signed_in
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def log_lines() -> Iterator[Callable[[], list[dict]]]:
    """The JSON lines the app writes during the test, as the stdout handler writes them."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(telemetry.JsonFormatter(project="ac215-map"))
    root = logging.getLogger()
    root.addHandler(handler)
    previous_level, root.level = root.level, logging.INFO
    try:
        # The test client logs its own requests (httpx2); only the app's lines count
        yield lambda: [entry for entry in map(json.loads, stream.getvalue().splitlines())
                       if entry["component"] != "httpx2"]
    finally:
        root.removeHandler(handler)
        root.setLevel(previous_level)


def ask(client: TestClient):
    return client.post("/api/v1/me/ask", json={"messages": [{"role": "user", "content": QUESTION}]})


def test_health_checks_are_neither_traced_nor_logged(spans: InMemorySpanExporter, log_lines) -> None:
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert "X-Trace-ID" not in response.headers
    assert spans.get_finished_spans() == ()
    assert log_lines() == []


def test_a_question_is_one_trace_from_the_request_to_the_tools(chat, spans: InMemorySpanExporter,
                                                               log_lines) -> None:
    response = ask(chat())

    assert response.status_code == 200
    trace_id = response.headers["X-Trace-ID"]
    finished = spans.get_finished_spans()
    assert {format(span.context.trace_id, "032x") for span in finished} == {trace_id}
    by_name = {span.name: span for span in finished}
    assert {"POST /api/v1/me/ask", "invoke_agent agent", "execute_tool search_patient_records"} <= set(by_name)
    assert any(name.startswith("chat ") for name in by_name)   # one span per model call

    request = by_name["POST /api/v1/me/ask"]
    assert request.attributes["http.route"] == "/api/v1/me/ask"
    assert request.attributes["map.chat_turn"] == 1
    assert request.attributes["map.patient_ref"] == telemetry.patient_ref(PATIENT, SESSION_SECRET)
    agent_run = by_name["invoke_agent agent"]
    assert agent_run.parent.span_id == request.context.span_id
    assert by_name["execute_tool search_patient_records"].attributes["map.search.results"] == 1

    [finished_line] = [line for line in log_lines() if line.get("event") == "request_finished"]
    assert finished_line["route"] == "/api/v1/me/ask" and finished_line["status"] == 200
    assert finished_line["trace_id"] == trace_id
    assert finished_line["logging.googleapis.com/trace"] == f"projects/ac215-map/traces/{trace_id}"


def test_no_signal_holds_the_question_the_record_the_answer_or_the_patient_id(
        chat, spans: InMemorySpanExporter, log_lines) -> None:
    response = ask(chat())
    assert ANSWER in response.json()["response"]   # the user gets the answer, the signals don't

    signals = [json.dumps(dict(span.attributes or {}), default=str) for span in spans.get_finished_spans()]
    signals += [json.dumps(dict(event.attributes or {}), default=str)
                for span in spans.get_finished_spans() for event in span.events]
    signals += [span.name for span in spans.get_finished_spans()]
    signals += [json.dumps(line) for line in log_lines()]
    for text in PRIVATE:
        assert not [signal for signal in signals if text in signal], f"{text} leaked into a signal"


def test_a_failed_tool_is_recorded_even_when_the_agent_answers(chat, spans: InMemorySpanExporter,
                                                               log_lines) -> None:
    def unreachable(question: str, patient_id: str, top_k: int) -> RetrievalResult:
        raise DatabaseConnectionError("The retrieval database cannot be reached.")

    app.dependency_overrides[get_record_retriever] = lambda: unreachable
    response = ask(chat())

    assert response.status_code == 200   # the tool points the model to FHIR instead
    [failed] = [line for line in log_lines() if line.get("event") == "tool_failed"]
    assert failed["error_class"] == "postgres_unavailable" and failed["failure_level"] == "tool"
    assert failed["trace_id"] == response.headers["X-Trace-ID"]
    tool = next(span for span in spans.get_finished_spans() if span.name == "execute_tool search_patient_records")
    assert tool.attributes["map.error_class"] == "postgres_unavailable"


@pytest.mark.parametrize(("error", "status", "error_class"), [
    (ModelHTTPError(429, "gemini", body="RESOURCE_EXHAUSTED"), 503, "model_quota"),
    (UsageLimitExceeded("The next request would exceed the request_limit of 50"), 500, "step_limit"),
])
def test_a_failed_question_gives_a_safe_message_whose_trace_id_finds_the_details(
        chat, log_lines, error: Exception, status: int, error_class: str) -> None:
    class FailingAgent:
        async def run(self, **kwargs: object) -> None:
            raise error

    app.dependency_overrides[get_conversational_agent] = lambda: FailingAgent()
    response = ask(chat())

    assert response.status_code == status
    body = response.json()
    assert body["error_class"] == error_class and body["trace_id"] == response.headers["X-Trace-ID"]
    assert str(error) not in response.text
    [failed] = [line for line in log_lines() if line.get("trace_id") == body["trace_id"]
                and line.get("event") == "request_failed"]
    assert failed["error_class"] == error_class and failed["severity"] == "ERROR"


def test_an_unhandled_error_still_gets_a_safe_answer(monkeypatch: pytest.MonkeyPatch, chat, log_lines) -> None:
    def broken_page(patient_id: str, resource_type: str, offset: int = 0) -> list[records.RecordLine]:
        raise RuntimeError("private failure details")

    monkeypatch.setattr(records, "BROWSABLE_TYPES", {"Condition": "-onset-date"})
    monkeypatch.setattr(records, "record_page", broken_page)
    response = chat().get("/api/v1/me/records/Condition")

    assert response.status_code == 500
    assert response.json()["error_class"] == "internal"
    assert "private failure details" not in response.text
    [finished] = [line for line in log_lines() if line.get("event") == "request_finished"]
    assert finished["route"] == "/api/v1/me/records/{resource_type}" and finished["status"] == 500
