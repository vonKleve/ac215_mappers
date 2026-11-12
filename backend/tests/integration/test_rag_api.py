from collections.abc import Iterator
import re

import pytest
from fastapi.testclient import TestClient

from api.dependencies import get_rag_engine
from application import sessions
from main import app
from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.context import ContextBuilder
from domains.retrieval.errors import DatabaseUnavailableError, IndexCompatibilityError
from domains.retrieval.interfaces import EvidenceStore, QueryEmbedder
from domains.retrieval.models import EvidenceItem, IndexMetadata
from domains.retrieval.service import RAGEngine


def index_metadata(dataset_id: str = "", index_version: str = "") -> IndexMetadata:
    return IndexMetadata(
        model_id="test-model",
        revision="test-revision",
        dimension=4,
        normalization="l2",
        metric="cosine",
        chunking_version="api-test-v1",
        dataset_id=dataset_id,
        index_version=index_version,
    )


class FakeEmbedder(QueryEmbedder):
    @property
    def metadata(self) -> IndexMetadata:
        return index_metadata()

    def embed(self, text: str) -> list[float]:
        return [1.0, 0.0, 0.0, 0.0]


class InMemoryEvidenceStore(EvidenceStore):
    def __init__(self, evidence: list[EvidenceItem]) -> None:
        self._evidence = evidence

    def get_index_metadata(self, dataset_id: str, index_version: str) -> IndexMetadata:
        return index_metadata(dataset_id, index_version)

    def search(self, **kwargs: object) -> list[EvidenceItem]:
        patient_id = str(kwargs["patient_id"])
        return [item for item in self._evidence if item.patient_id == patient_id]


class FailingEngine:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def query(self, request: object) -> None:
        raise self._error

    search = query


def observation() -> EvidenceItem:
    return EvidenceItem(
        evidence_id="test-ds:v0:chunk-a",
        patient_id="patient-a",
        resource_type="Observation",
        resource_id="obs-a",
        chunk_id="chunk-a",
        text="Blood pressure was 120 over 80.",
        source_reference="Observation/obs-a",
        similarity_score=0.9,
        dataset_id="test-ds",
        index_version="v0",
    )


def engine_with(evidence: list[EvidenceItem]) -> RAGEngine:
    return RAGEngine(
        embedder=FakeEmbedder(),
        store=InMemoryEvidenceStore(evidence),
        context_builder=ContextBuilder(max_characters=6000),
        answerer=ExtractiveDraftAnswerer(),
        dataset_id="test-ds",
        index_version="v0",
        default_top_k=5,
        min_score=0.0,
    )


@pytest.fixture(autouse=True)
def clear_dependency_overrides(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-of-at-least-32-chars")   # signs session_header()
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def session_header(role: str = "admin") -> dict[str, str]:
    token, _ = sessions.issue(role, "patient-a")
    return {"X-MAP-Session": token}


def client_with_engine(engine: object) -> TestClient:
    """Signed in as an admin: the RAG routes serve admins only."""
    app.dependency_overrides[get_rag_engine] = lambda: engine
    return TestClient(app, headers=session_header())


@pytest.mark.parametrize("path", ["/api/v1/rag/query", "/api/v1/rag/search"])
def test_rag_routes_need_a_token(path: str) -> None:
    app.dependency_overrides[get_rag_engine] = lambda: engine_with([observation()])

    response = TestClient(app).post(path, json={"prompt": "Question", "patient_id": "patient-a"})

    assert response.status_code == 401
    assert response.json() == {"detail": "Not signed in, or the session expired."}


@pytest.mark.parametrize("path", ["/api/v1/rag/query", "/api/v1/rag/search"])
def test_rag_routes_refuse_a_patient_session(path: str) -> None:
    # Even for that patient's own records: the request names the patient, so it is an admin tool
    app.dependency_overrides[get_rag_engine] = lambda: engine_with([observation()])

    response = TestClient(app, headers=session_header("patient")).post(
        path, json={"prompt": "Question", "patient_id": "patient-a"})

    assert response.status_code == 403
    assert response.json() == {"detail": "Admins only."}


def test_an_admin_searches_the_patient_in_the_body_not_the_session() -> None:
    # The admin's session names patient-a; the RAG routes read any patient's index
    other = observation().model_copy(update={"patient_id": "patient-b", "chunk_id": "chunk-b",
                                             "evidence_id": "test-ds:v0:chunk-b"})
    client = client_with_engine(engine_with([observation(), other]))

    response = client.post("/api/v1/rag/search", json={"prompt": "Blood pressure?", "patient_id": "patient-b"})

    assert response.status_code == 200
    assert [item["patient_id"] for item in response.json()["evidence"]] == ["patient-b"]


def test_answered_response_includes_structured_evidence_and_metadata() -> None:
    client = client_with_engine(engine_with([observation()]))

    response = client.post(
        "/api/v1/rag/query",
        json={
            "prompt": "What was the blood pressure?",
            "patient_id": "patient-a",
            "top_k": 3,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered"
    assert body["answer"].endswith("[test-ds:v0:chunk-a]")
    assert body["evidence"][0]["source_reference"] == "Observation/obs-a"
    assert body["query_metadata"]["retrieval_count"] == 1


def test_search_returns_ranked_evidence_and_delivered_chunks() -> None:
    client = client_with_engine(engine_with([observation()]))

    response = client.post(
        "/api/v1/rag/search",
        json={"prompt": "What was the blood pressure?", "patient_id": "patient-a", "top_k": 8},
    )

    assert response.status_code == 200
    body = response.json()
    assert [item["chunk_id"] for item in body["evidence"]] == ["chunk-a"]
    assert body["delivered_chunk_ids"] == ["chunk-a"]
    assert body["context_char_budget"] == 6000
    assert "answer" not in body


@pytest.mark.parametrize(
    ("error", "status_code"),
    [(DatabaseUnavailableError("postgresql://postgres:secret-password@db/ehr_db"), 503),
     (RuntimeError("private failure details"), 500)],
)
def test_search_failures_are_sanitized(error: Exception, status_code: int) -> None:
    client = client_with_engine(FailingEngine(error))

    response = client.post("/api/v1/rag/search", json={"prompt": "Question", "patient_id": "patient-a"})

    assert response.status_code == status_code
    assert "secret-password" not in response.text
    assert "private failure details" not in response.text


def test_no_results_returns_insufficient_evidence() -> None:
    client = client_with_engine(engine_with([]))

    response = client.post(
        "/api/v1/rag/query",
        json={"prompt": "Unknown fact?", "patient_id": "patient-a"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "insufficient_evidence"
    assert response.json()["evidence"] == []


def test_invalid_engine_configuration_returns_sanitized_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAG_TOP_K", "private-invalid-top-k")
    client = TestClient(app, raise_server_exceptions=False, headers=session_header())

    response = client.post(
        "/api/v1/rag/query",
        json={"prompt": "Question", "patient_id": "patient-a"},
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "RAG service configuration is unavailable."}
    assert "private-invalid-top-k" not in response.text
    assert "RAG_TOP_K" not in response.text


@pytest.mark.parametrize(
    "error",
    [
        DatabaseUnavailableError(
            "postgresql://postgres:secret-password@database:5432/ehr_db"
        ),
        IndexCompatibilityError("private index internals"),
    ],
)
def test_backend_failures_return_sanitized_503(error: Exception) -> None:
    client = client_with_engine(FailingEngine(error))

    response = client.post(
        "/api/v1/rag/query",
        json={"prompt": "Question", "patient_id": "patient-a"},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "RAG evidence service is unavailable."
    assert response.json()["trace_id"] == response.headers["X-Trace-ID"]
    assert "secret-password" not in response.text
    assert "private index internals" not in response.text


def test_unexpected_failure_returns_sanitized_500_with_trace_id() -> None:
    client = client_with_engine(FailingEngine(RuntimeError("private failure details")))

    response = client.post(
        "/api/v1/rag/query",
        json={"prompt": "Question", "patient_id": "patient-a"},
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "RAG request failed.", "error_class": "internal",
                               "trace_id": response.headers["X-Trace-ID"]}
    assert "private failure details" not in response.text
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Trace-ID"])


@pytest.mark.parametrize(
    "payload",
    [
        {"prompt": "   ", "patient_id": "patient-a"},
        {"prompt": "x" * 4001, "patient_id": "patient-a"},
        {"prompt": "Question"},
        {"prompt": "Question", "patient_id": "patient-a", "top_k": 0},
        {"prompt": "Question", "patient_id": "patient-a", "top_k": 21},
    ],
)
def test_invalid_request_payload_returns_422(payload: dict[str, object]) -> None:
    client = client_with_engine(engine_with([]))

    response = client.post("/api/v1/rag/query", json=payload)

    assert response.status_code == 422
