from datetime import UTC, datetime

import pytest

from domains.retrieval.errors import AuthorizationError, IndexCompatibilityError
from domains.retrieval.interfaces import DraftAnswerer, EvidenceStore, QueryEmbedder
from domains.retrieval.models import (
    AccessScope,
    EvidenceItem,
    IndexMetadata,
    RetrievalRequest,
)
from domains.retrieval.service import RAGEngine


def index_metadata(*, model_id: str = "map-token-hash") -> IndexMetadata:
    return IndexMetadata(
        model_id=model_id,
        revision="v1",
        dimension=128,
        normalization="l2",
        metric="cosine",
        chunking_version="fhir-resource-v1",
        dataset_id="coherent-synthea",
        index_version="v0",
    )


def evidence_item() -> EvidenceItem:
    return EvidenceItem(
        evidence_id="evidence-1",
        patient_id="patient-a",
        resource_type="Observation",
        resource_id="observation-1",
        chunk_id="chunk-1",
        text="Systolic blood pressure was 120 mmHg.",
        event_time=datetime(2025, 1, 2, tzinfo=UTC),
        source_reference="Observation/observation-1",
        source_uri="http://localhost:8080/fhir/Observation/observation-1",
        similarity_score=0.91,
        dataset_id="coherent-synthea",
        index_version="v0",
        metadata={"code": "8480-6"},
    )


class RecordingEmbedder(QueryEmbedder):
    def __init__(self, metadata: IndexMetadata | None = None) -> None:
        self._metadata = metadata or index_metadata()
        self.calls = 0

    @property
    def metadata(self) -> IndexMetadata:
        return self._metadata

    def embed(self, text: str) -> list[float]:
        self.calls += 1
        return [1.0] + [0.0] * 127


class RecordingStore(EvidenceStore):
    def __init__(
        self,
        *,
        metadata: IndexMetadata | None = None,
        evidence: list[EvidenceItem] | None = None,
    ) -> None:
        self.metadata = metadata or index_metadata()
        self.evidence = evidence or []
        self.metadata_calls = 0
        self.search_calls = 0
        self.last_search: dict[str, object] | None = None

    def get_index_metadata(self, dataset_id: str, index_version: str) -> IndexMetadata:
        self.metadata_calls += 1
        return self.metadata

    def search(self, **kwargs: object) -> list[EvidenceItem]:
        self.search_calls += 1
        self.last_search = kwargs
        return self.evidence


class PassThroughContextBuilder:
    def build(self, evidence: list[EvidenceItem]) -> list[EvidenceItem]:
        return evidence


class RecordingAnswerer(DraftAnswerer):
    def __init__(self) -> None:
        self.calls = 0

    def answer(self, prompt: str, evidence: list[EvidenceItem]) -> str:
        self.calls += 1
        return "The indexed observation reports 120 mmHg. [evidence-1]"


def build_engine(
    *,
    embedder: RecordingEmbedder | None = None,
    store: RecordingStore | None = None,
    answerer: RecordingAnswerer | None = None,
) -> tuple[RAGEngine, RecordingEmbedder, RecordingStore, RecordingAnswerer]:
    actual_embedder = embedder or RecordingEmbedder()
    actual_store = store or RecordingStore()
    actual_answerer = answerer or RecordingAnswerer()
    return (
        RAGEngine(
            embedder=actual_embedder,
            store=actual_store,
            context_builder=PassThroughContextBuilder(),
            answerer=actual_answerer,
            dataset_id="coherent-synthea",
            index_version="v0",
            default_top_k=5,
            min_score=0.0,
        ),
        actual_embedder,
        actual_store,
        actual_answerer,
    )


def local_scope(*allowed_patient_ids: str) -> AccessScope:
    return AccessScope(
        subject_id="demo-user",
        allowed_patient_ids=frozenset(allowed_patient_ids),
        role="local-demo",
        purpose="course-demo",
    )


def test_rejects_unauthorized_patient_before_external_work() -> None:
    engine, embedder, store, answerer = build_engine()

    with pytest.raises(AuthorizationError):
        engine.query(
            RetrievalRequest(prompt="What was the blood pressure?", patient_id="patient-b"),
            local_scope("patient-a"),
        )

    assert embedder.calls == 0
    assert store.metadata_calls == 0
    assert store.search_calls == 0
    assert answerer.calls == 0


def test_rejects_incompatible_embedding_index_metadata() -> None:
    store = RecordingStore(metadata=index_metadata(model_id="different-model"))
    engine, embedder, _, answerer = build_engine(store=store)

    with pytest.raises(IndexCompatibilityError):
        engine.query(
            RetrievalRequest(prompt="What was the blood pressure?", patient_id="patient-a"),
            local_scope("patient-a"),
        )

    assert embedder.calls == 0
    assert store.search_calls == 0
    assert answerer.calls == 0


def test_returns_insufficient_evidence_without_calling_answerer() -> None:
    engine, _, store, answerer = build_engine(store=RecordingStore(evidence=[]))

    response = engine.query(
        RetrievalRequest(prompt="What was the blood pressure?", patient_id="patient-a"),
        local_scope("patient-a"),
    )

    assert response.status == "insufficient_evidence"
    assert response.answer == "The indexed record does not contain enough evidence to answer this question."
    assert response.evidence == []
    assert answerer.calls == 0
    assert store.last_search is not None
    assert store.last_search["allowed_patient_ids"] == frozenset({"patient-a"})


def test_returns_grounded_answer_and_query_metadata() -> None:
    item = evidence_item()
    engine, _, _, answerer = build_engine(store=RecordingStore(evidence=[item]))

    response = engine.query(
        RetrievalRequest(
            prompt="What was the blood pressure?",
            patient_id="patient-a",
            top_k=3,
        ),
        local_scope("patient-a"),
    )

    assert response.status == "answered"
    assert response.answer.endswith("[evidence-1]")
    assert response.evidence == [item]
    assert response.query_metadata.patient_id == "patient-a"
    assert response.query_metadata.retrieval_count == 1
    assert response.query_metadata.dataset_id == "coherent-synthea"
    assert response.query_metadata.index_version == "v0"
    assert response.query_metadata.embedding_model_id == "map-token-hash"
    assert answerer.calls == 1
