import os
from collections.abc import Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import numpy as np
import psycopg
import pytest
from psycopg import sql

from adapters.embeddings.minilm_query_adapter import MiniLMQueryEmbedder
from adapters.store.chunk_store import PgVectorStore
from adapters.store.ingestion_adapter import IngestionEvidenceStore
from adapters.store.ingestion_metadata import IngestionIndexMetadata
from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.chunks import Chunk
from domains.retrieval.context import ContextBuilder
from domains.retrieval.models import RetrievalRequest
from domains.retrieval.service import RAGEngine


TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql://postgres:mysecretpassword@localhost:5433/ehr_db",
)
MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DIM = 384


def unit_vector(similarity: float) -> np.ndarray:
    """A unit vector whose cosine similarity to QUERY is `similarity`."""
    vector = np.zeros(DIM, dtype=np.float32)
    vector[0] = similarity
    vector[1] = np.sqrt(1.0 - similarity**2)
    return vector


QUERY = unit_vector(1.0)


class FakeMiniLMBackend:
    """Stands in for FastEmbed so no model is downloaded."""

    model_name = MODEL
    dim = DIM

    def embed_query(self, text: str) -> np.ndarray:
        return QUERY


@pytest.fixture
def isolated_database_url() -> Iterator[str]:
    schema_name = f"test_rag_e2e_{uuid4().hex}"
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
        connection.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name))
        )

    parsed = urlsplit(TEST_DATABASE_URL)
    query = dict(parse_qsl(parsed.query))
    # The isolated schema comes first, so `chunks`/`chunk_datasets` are created and
    # resolved there; public stays on the path for the pgvector `vector` type.
    query["options"] = f"-csearch_path={schema_name},public"
    isolated_url = urlunsplit(parsed._replace(query=urlencode(query)))
    try:
        yield isolated_url
    finally:
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema_name))
            )


@pytest.fixture
def backend(isolated_database_url: str) -> Iterator[PgVectorStore]:
    store = PgVectorStore(isolated_database_url)
    try:
        yield store
    finally:
        store.close()   # the store keeps its connection open between calls


def chunk(chunk_id: str, patient_id: str, dataset: str, text: str) -> Chunk:
    return Chunk(
        id=chunk_id,
        patient_id=patient_id,
        resource_type="Observation",
        text=text,
        source_ids=[f"Observation/{chunk_id}"],
        dataset=dataset,
    )


def test_real_pipeline_returns_only_requested_patient_and_dataset_evidence(
    backend: PgVectorStore,
) -> None:
    backend.ensure_schema(DIM)
    # `chunks` has `id` as its only primary key, so every chunk needs a distinct id.
    backend.upsert(
        [
            chunk("a-1", "patient-a", "test-ds", "Blood pressure was 120 over 80."),
            chunk("a-2", "patient-a", "test-ds", "A second blood pressure reading."),
            # Closer to the query than patient-a's chunks, but another patient
            chunk("b-secret", "patient-b", "test-ds", "Patient B private observation."),
            # Closest of all, but another dataset
            chunk("a-other-ds", "patient-a", "other-ds", "Row from another dataset."),
        ],
        [unit_vector(0.6), unit_vector(0.5), unit_vector(0.9), unit_vector(1.0)],
    )
    backend.record_dataset("test-ds", MODEL)
    backend.record_dataset("other-ds", MODEL)
    # Everything was written to the isolated schema, not the real public tables
    assert set(backend.stats()) == {"test-ds", "other-ds"}

    engine = RAGEngine(
        embedder=MiniLMQueryEmbedder(FakeMiniLMBackend()),
        store=IngestionEvidenceStore(backend, metadata_loader=IngestionIndexMetadata(backend)),
        context_builder=ContextBuilder(max_characters=6000),
        answerer=ExtractiveDraftAnswerer(),
        dataset_id="test-ds",
        index_version="unrecorded",
        default_top_k=5,
        min_score=0.0,
    )

    response = engine.query(
        RetrievalRequest(
            prompt="What was the patient's blood pressure?",
            patient_id="patient-a",
        ),
    )

    assert response.status == "answered"
    assert response.evidence
    assert {item.patient_id for item in response.evidence} == {"patient-a"}
    chunk_ids = [item.chunk_id for item in response.evidence]
    assert chunk_ids == ["a-1", "a-2"]
    assert "b-secret" not in chunk_ids
    assert "a-other-ds" not in chunk_ids
    for item in response.evidence:
        assert item.dataset_id == "test-ds"
        assert f"[{item.evidence_id}]" in response.answer
