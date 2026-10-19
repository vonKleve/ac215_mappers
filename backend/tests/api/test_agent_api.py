import importlib
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.models.test import TestModel

from api.dependencies import get_access_scope, get_patient_labels
from domains.retrieval.models import AccessScope, QueryMetadata, RetrievalResult
# agent/__init__.py exports the Agent object under the module's own name, so get the module itself
map_agent_module = importlib.import_module("agent.map_agent")
from main import app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, list[str]]]:
    retrieved_for: list[str] = []

    def fake_retrieve(question: str, patient_id: str | None = None, top_k: int = 5) -> RetrievalResult:
        retrieved_for.append(patient_id or "")
        metadata = QueryMetadata(patient_id=patient_id or "", retrieval_count=0, dataset_id="ds",
                                 index_version="unrecorded", embedding_model_id="m", embedding_revision="r")
        return RetrievalResult(evidence=[], query_metadata=metadata)

    monkeypatch.setattr(map_agent_module, "retrieve_patient_records", fake_retrieve)
    monkeypatch.setattr(map_agent_module.map_agent, "model", TestModel(call_tools=["search_patient_records"]))
    app.dependency_overrides[get_access_scope] = lambda: AccessScope(
        subject_id="api-test-user", allowed_patient_ids=frozenset({"patient-a", "patient-b"}),
        role="local-demo", purpose="api-test",
    )
    app.dependency_overrides[get_patient_labels] = lambda: {"patient-a": "Ada Example, gender female"}
    try:
        yield TestClient(app), retrieved_for
    finally:
        app.dependency_overrides.clear()


def test_patients_lists_allowed_ids_with_labels(client) -> None:
    test_client, _ = client
    response = test_client.get("/api/v1/agent/patients")
    assert response.status_code == 200
    assert response.json() == [
        {"patient_id": "patient-a", "label": "Ada Example, gender female"},
        {"patient_id": "patient-b", "label": "patient-b"},
    ]


def test_ask_refuses_a_patient_outside_the_allowed_list(client) -> None:
    test_client, retrieved_for = client
    response = test_client.post("/api/v1/agent/ask", json={
        "patient_id": "patient-z", "messages": [{"role": "user", "content": "Hi"}]})
    assert response.status_code == 403
    assert retrieved_for == []


def test_ask_runs_the_agent_for_the_requested_patient(client) -> None:
    test_client, retrieved_for = client
    response = test_client.post("/api/v1/agent/ask", json={
        "patient_id": "patient-b", "messages": [{"role": "user", "content": "What are my conditions?"}]})
    assert response.status_code == 200
    assert retrieved_for == ["patient-b"]
    assert "No matching records" in response.json()["response"]


def test_ask_accepts_earlier_messages(client) -> None:
    # (TestModel only calls tools on a fresh conversation, so this checks the history is accepted)
    test_client, _ = client
    response = test_client.post("/api/v1/agent/ask", json={
        "patient_id": "patient-b",
        "messages": [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"},
                     {"role": "user", "content": "What are my conditions?"}],
    })
    assert response.status_code == 200


def test_ask_requires_a_patient(client) -> None:
    test_client, _ = client
    response = test_client.post("/api/v1/agent/ask", json={"messages": [{"role": "user", "content": "Hi"}]})
    assert response.status_code == 422
