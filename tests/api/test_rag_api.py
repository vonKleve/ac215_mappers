from collections.abc import Iterator
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_access_scope, get_rag_engine
from app.main import app
from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.context import ContextBuilder
from domains.retrieval.embeddings.provider import TokenHashEmbeddingProvider
from domains.retrieval.errors import DatabaseUnavailableError, IndexCompatibilityError
from domains.retrieval.interfaces import EvidenceStore
from domains.retrieval.models import AccessScope, EvidenceItem, IndexMetadata
from domains.retrieval.service import RAGEngine


class InMemoryEvidenceStore(EvidenceStore):
    def __init__(self, evidence: list[EvidenceItem]) -> None:
        self._evidence = evidence

    def get_index_metadata(self, dataset_id: str, index_version: str) -> IndexMetadata:
        return IndexMetadata(
            model_id="map-token-hash",
            revision="v1",
            dimension=128,
            normalization="l2",
            metric="cosine",
            chunking_version="api-test-v1",
            dataset_id=dataset_id,
            index_version=index_version,
        )

    def search(self, **kwargs: object) -> list[EvidenceItem]:
        patient_id = str(kwargs["patient_id"])
        return [item for item in self._evidence if item.patient_id == patient_id]


class FailingEngine:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def query(self, request: object, access_scope: object) -> None:
        raise self._error


def demo_scope() -> AccessScope:
    return AccessScope(
        subject_id="api-test-user",
        allowed_patient_ids=frozenset({"patient-a"}),
        role="local-demo",
        purpose="api-test",
    )


def observation() -> EvidenceItem:
    return EvidenceItem(
        evidence_id="coherent-synthea:v0:chunk-a",
        patient_id="patient-a",
        resource_type="Observation",
        resource_id="obs-a",
        chunk_id="chunk-a",
        text="Blood pressure was 120 over 80.",
        source_reference="Observation/obs-a",
        similarity_score=0.9,
        dataset_id="coherent-synthea",
        index_version="v0",
    )


def engine_with(evidence: list[EvidenceItem]) -> RAGEngine:
    return RAGEngine(
        embedder=TokenHashEmbeddingProvider(),
        store=InMemoryEvidenceStore(evidence),
        context_builder=ContextBuilder(max_characters=6000),
        answerer=ExtractiveDraftAnswerer(),
        dataset_id="coherent-synthea",
        index_version="v0",
        default_top_k=5,
        min_score=0.0,
    )


@pytest.fixture(autouse=True)
def clear_dependency_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def client_with_engine(engine: object) -> TestClient:
    app.dependency_overrides[get_rag_engine] = lambda: engine
    app.dependency_overrides[get_access_scope] = demo_scope
    return TestClient(app)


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
    assert body["answer"].endswith("[coherent-synthea:v0:chunk-a]")
    assert body["evidence"][0]["source_reference"] == "Observation/obs-a"
    assert body["query_metadata"]["retrieval_count"] == 1


def test_no_results_returns_insufficient_evidence() -> None:
    client = client_with_engine(engine_with([]))

    response = client.post(
        "/api/v1/rag/query",
        json={"prompt": "Unknown fact?", "patient_id": "patient-a"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "insufficient_evidence"
    assert response.json()["evidence"] == []


def test_unauthorized_patient_returns_403() -> None:
    client = client_with_engine(engine_with([observation()]))

    response = client.post(
        "/api/v1/rag/query",
        json={"prompt": "Private question", "patient_id": "patient-b"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Access to the requested patient is not allowed."}


def test_missing_demo_scope_configuration_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEMO_ALLOWED_PATIENT_IDS", raising=False)
    app.dependency_overrides[get_rag_engine] = lambda: engine_with([])
    client = TestClient(app)

    response = client.post(
        "/api/v1/rag/query",
        json={"prompt": "Question", "patient_id": "patient-a"},
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "RAG service configuration is unavailable."}


def test_invalid_engine_configuration_returns_sanitized_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEMO_ALLOWED_PATIENT_IDS", "patient-a")
    monkeypatch.setenv("RAG_CHUNKS_TABLE", "private-invalid-table-name")
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post(
        "/api/v1/rag/query",
        json={"prompt": "Question", "patient_id": "patient-a"},
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "RAG service configuration is unavailable."}
    assert "private-invalid-table-name" not in response.text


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
    assert response.json() == {"detail": "RAG evidence service is unavailable."}
    assert "secret-password" not in response.text
    assert "private index internals" not in response.text


def test_unexpected_failure_returns_sanitized_500_with_request_id() -> None:
    client = client_with_engine(FailingEngine(RuntimeError("private failure details")))

    response = client.post(
        "/api/v1/rag/query",
        json={"prompt": "Question", "patient_id": "patient-a"},
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "RAG request failed."}
    assert "private failure details" not in response.text
    assert UUID(response.headers["X-Request-ID"]).version == 4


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
