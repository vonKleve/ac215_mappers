import importlib
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.models.test import TestModel

from api.dependencies import get_patient_directory, get_record_retriever
from domains.retrieval.models import QueryMetadata, RetrievalResult
from main import app

# agent/__init__.py exports the Agent object under the module's own name, so get the module itself
map_agent_module = importlib.import_module("agent.map_agent")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, list[str]]]:
    retrieved_for: list[str] = []

    def fake_retrieve(question: str, patient_id: str, top_k: int) -> RetrievalResult:
        retrieved_for.append(patient_id)
        metadata = QueryMetadata(patient_id=patient_id, retrieval_count=0, dataset_id="ds",
                                 index_version="unrecorded", embedding_model_id="m", embedding_revision="r")
        return RetrievalResult(evidence=[], query_metadata=metadata)

    monkeypatch.setattr(map_agent_module.map_agent, "model", TestModel(call_tools=["search_patient_records"]))
    app.dependency_overrides[get_patient_directory] = lambda: {
        "patient-a": "Ada Example, gender female", "patient-b": "Bob Example, gender male"}
    app.dependency_overrides[get_record_retriever] = lambda: fake_retrieve
    try:
        yield TestClient(app), retrieved_for
    finally:
        app.dependency_overrides.clear()


def test_patients_lists_the_served_dataset(client) -> None:
    test_client, _ = client
    response = test_client.get("/api/v1/agent/patients")
    assert response.status_code == 200
    assert response.json() == [
        {"patient_id": "patient-a", "label": "Ada Example, gender female"},
        {"patient_id": "patient-b", "label": "Bob Example, gender male"},
    ]


def test_ask_refuses_a_patient_outside_the_dataset(client) -> None:
    test_client, retrieved_for = client
    response = test_client.post("/api/v1/agent/ask", json={
        "patient_id": "patient-z", "messages": [{"role": "user", "content": "Hi"}]})
    assert response.status_code == 404
    assert retrieved_for == []


def test_ask_searches_only_the_requested_patient(client) -> None:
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
