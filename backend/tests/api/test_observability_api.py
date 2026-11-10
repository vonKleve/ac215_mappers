"""What one request leaves behind: one log line, and nothing private (api/observability.py,
application/telemetry.py).

Gemini is replaced by pydantic-ai's TestModel, the record search by a fake.
"""
import importlib
import io
import json
import logging
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.models.test import TestModel

from api.dependencies import get_record_retriever
from application import sessions, telemetry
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
    handler.setFormatter(telemetry.JsonFormatter())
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


def test_health_checks_are_not_logged(log_lines) -> None:
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert log_lines() == []


def test_a_question_leaves_one_request_line(chat, log_lines) -> None:
    response = ask(chat())

    assert response.status_code == 200
    [finished_line] = [line for line in log_lines() if line.get("event") == "request_finished"]
    assert finished_line["route"] == "/api/v1/me/ask" and finished_line["status"] == 200
    assert finished_line["method"] == "POST" and finished_line["duration_ms"] >= 0


def test_no_log_line_holds_the_question_the_record_the_answer_or_the_patient_id(chat, log_lines) -> None:
    response = ask(chat())
    assert ANSWER in response.json()["response"]   # the user gets the answer, the logs don't

    lines = [json.dumps(line) for line in log_lines()]
    assert lines
    for text in PRIVATE:
        assert not [line for line in lines if text in line], f"{text} leaked into a log line"
