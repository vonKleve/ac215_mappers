# POST /api/v1/rag/chunks with a fake chunk store: what it returns, in which order, and its errors.
# The session checks (401 without one, 403 for a patient) are in test_api_contract.py.
from collections.abc import Iterator
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from api.dependencies import get_settings
from application import record_chunks, sessions
from main import app

# A history chunk holds several readings; obs-1 also has its own chunk
CHUNKS = {"obs-1": ("obs-1", "Laboratory on 2026-06-02: HbA1c = 6.15 %"),
          "obs-2": ("series:hba1c", "History of HbA1c: 6.15 % [Observation/obs-1], 5.9 % [Observation/obs-2]")}


# Stands in for PgVectorStore: knows CHUNKS for patient-a in demo-ds, and records each call
class FakeStore:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple] = []
        self.error = error

    def record_chunks(self, patient_id: str, dataset: str, record_ids: list[str]) -> dict[str, tuple[str, str]]:
        self.calls.append((patient_id, dataset, record_ids))
        if self.error:
            raise self.error
        known = CHUNKS if (patient_id, dataset) == ("patient-a", "demo-ds") else {}
        return {record_id: known[record_id] for record_id in record_ids if record_id in known}


@pytest.fixture(autouse=True)
def admin(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-of-at-least-32-chars")
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(dataset_id="demo-ds", database_url="db")
    yield
    app.dependency_overrides.clear()


def ask(monkeypatch: pytest.MonkeyPatch, store: FakeStore, body: dict) -> object:
    monkeypatch.setattr(record_chunks.wiring, "chunk_store", lambda settings: store)
    token, _ = sessions.issue("admin", "patient-a")
    return TestClient(app, headers={"X-MAP-Session": token}).post("/api/v1/rag/chunks", json=body)


def test_each_cited_record_gets_its_own_chunk_or_one_that_holds_it(monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore()
    body = {"patient_id": "patient-a",
            "record_ids": ["Observation/obs-2", "Observation/obs-1", "Observation/unknown", "Observation/obs-2"]}

    response = ask(monkeypatch, store, body)

    assert response.status_code == 200
    assert response.json() == {"dataset_id": "demo-ds", "chunks": [
        {"record_id": "Observation/obs-2", "chunk_id": "series:hba1c", "text": CHUNKS["obs-2"][1]},
        {"record_id": "Observation/obs-1", "chunk_id": "obs-1", "text": CHUNKS["obs-1"][1]},
    ]}   # in the order asked, once each; a record with no chunk is left out
    # The store gets bare FHIR IDs, the patient asked about and the search's own dataset
    assert store.calls == [("patient-a", "demo-ds", ["obs-1", "obs-2", "unknown"])]


def test_another_patients_records_have_no_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    response = ask(monkeypatch, FakeStore(), {"patient_id": "patient-b", "record_ids": ["Observation/obs-1"]})

    assert response.json() == {"dataset_id": "demo-ds", "chunks": []}


@pytest.mark.parametrize("body", [{"patient_id": "patient-a", "record_ids": []},
                                  {"patient_id": "patient-a", "record_ids": ["Observation/obs-1", " "]},
                                  {"patient_id": " ", "record_ids": ["Observation/obs-1"]},
                                  {"patient_id": "patient-a", "record_ids": ["x"] * 201}],
                         ids=["no-records", "blank-record", "blank-patient", "too-many"])
def test_invalid_requests_are_refused(monkeypatch: pytest.MonkeyPatch, body: dict) -> None:
    store = FakeStore()

    response = ask(monkeypatch, store, body)

    assert response.status_code == 422
    assert store.calls == []


def test_a_database_failure_is_a_503_with_a_safe_message(monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore(error=psycopg.OperationalError("connection refused to 10.0.0.3"))

    response = ask(monkeypatch, store, {"patient_id": "patient-a", "record_ids": ["Observation/obs-1"]})

    assert response.status_code == 503
    assert response.json()["detail"] == "RAG evidence service is unavailable."
    assert "10.0.0.3" not in response.text
