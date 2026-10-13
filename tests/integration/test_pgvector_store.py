import os
from collections.abc import Iterator

import psycopg
import pytest
from psycopg.types.json import Jsonb

from domains.retrieval.embeddings.provider import TokenHashEmbeddingProvider
from domains.retrieval.store.pgvector_store import PgVectorEvidenceStore


TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql://postgres:mysecretpassword@localhost:5433/ehr_db",
)
CHUNKS_TABLE = "test_rag_chunks"
METADATA_TABLE = "test_rag_index_metadata"


def vector_literal(values: list[float]) -> str:
    return "[" + ",".join(f"{value:.12g}" for value in values) + "]"


@pytest.fixture(scope="module")
def prepared_store() -> Iterator[PgVectorEvidenceStore]:
    embedder = TokenHashEmbeddingProvider()
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cursor.execute(f"DROP TABLE IF EXISTS {CHUNKS_TABLE}")
            cursor.execute(f"DROP TABLE IF EXISTS {METADATA_TABLE}")
            cursor.execute(
                f"""
                CREATE TABLE {METADATA_TABLE} (
                    dataset_id TEXT NOT NULL,
                    index_version TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    model_revision TEXT NOT NULL,
                    dimension INTEGER NOT NULL,
                    normalization TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    chunking_version TEXT NOT NULL,
                    PRIMARY KEY (dataset_id, index_version)
                )
                """
            )
            cursor.execute(
                f"""
                CREATE TABLE {CHUNKS_TABLE} (
                    chunk_id TEXT PRIMARY KEY,
                    patient_id TEXT NOT NULL,
                    content TEXT NOT NULL,
                    embedding VECTOR(128) NOT NULL,
                    resource_type TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    event_time TIMESTAMPTZ,
                    source_reference TEXT NOT NULL,
                    source_uri TEXT,
                    dataset_id TEXT NOT NULL,
                    index_version TEXT NOT NULL,
                    metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb
                )
                """
            )
            cursor.execute(
                f"INSERT INTO {METADATA_TABLE} VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    "coherent-synthea",
                    "v0",
                    "map-token-hash",
                    "v1",
                    128,
                    "l2",
                    "cosine",
                    "fhir-resource-v1",
                ),
            )
            rows = [
                (
                    "a-1",
                    "patient-a",
                    "Blood pressure was 120 over 80.",
                    embedder.embed("blood pressure"),
                    "Observation",
                    "obs-a-1",
                    "Observation/obs-a-1",
                    "coherent-synthea",
                    "v0",
                ),
                (
                    "a-2",
                    "patient-a",
                    "A second blood pressure observation was recorded.",
                    embedder.embed("blood pressure"),
                    "Observation",
                    "obs-a-2",
                    "Observation/obs-a-2",
                    "coherent-synthea",
                    "v0",
                ),
                (
                    "b-secret",
                    "patient-b",
                    "Patient B has a private secret observation.",
                    embedder.embed("private secret"),
                    "Observation",
                    "obs-b-1",
                    "Observation/obs-b-1",
                    "coherent-synthea",
                    "v0",
                ),
                (
                    "a-other-index",
                    "patient-a",
                    "This row belongs to a different index.",
                    embedder.embed("blood pressure"),
                    "Observation",
                    "obs-a-old",
                    "Observation/obs-a-old",
                    "coherent-synthea",
                    "old",
                ),
            ]
            for row in rows:
                cursor.execute(
                    f"""
                    INSERT INTO {CHUNKS_TABLE} (
                        chunk_id, patient_id, content, embedding, resource_type,
                        resource_id, source_reference, dataset_id, index_version, metadata
                    ) VALUES (%s, %s, %s, %s::vector, %s, %s, %s, %s, %s, %s)
                    """,
                    (*row[:3], vector_literal(row[3]), *row[4:], Jsonb({"fixture": True})),
                )

    yield PgVectorEvidenceStore(
        TEST_DATABASE_URL,
        chunks_table=CHUNKS_TABLE,
        metadata_table=METADATA_TABLE,
    )

    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS {CHUNKS_TABLE}")
            cursor.execute(f"DROP TABLE IF EXISTS {METADATA_TABLE}")


def test_loads_index_metadata(prepared_store: PgVectorEvidenceStore) -> None:
    metadata = prepared_store.get_index_metadata("coherent-synthea", "v0")

    assert metadata.model_id == "map-token-hash"
    assert metadata.revision == "v1"
    assert metadata.dimension == 128
    assert metadata.chunking_version == "fhir-resource-v1"


def test_search_ranks_ties_by_chunk_id_and_filters_index(
    prepared_store: PgVectorEvidenceStore,
) -> None:
    query = TokenHashEmbeddingProvider().embed("blood pressure")

    results = prepared_store.search(
        query_embedding=query,
        patient_id="patient-a",
        allowed_patient_ids=frozenset({"patient-a", "patient-b"}),
        dataset_id="coherent-synthea",
        index_version="v0",
        top_k=10,
        min_score=0.0,
    )

    assert [item.chunk_id for item in results] == ["a-1", "a-2"]
    assert all(item.index_version == "v0" for item in results)


def test_search_never_returns_a_higher_scoring_unauthorized_patient(
    prepared_store: PgVectorEvidenceStore,
) -> None:
    query = TokenHashEmbeddingProvider().embed("private secret")

    results = prepared_store.search(
        query_embedding=query,
        patient_id="patient-a",
        allowed_patient_ids=frozenset({"patient-a"}),
        dataset_id="coherent-synthea",
        index_version="v0",
        top_k=10,
        min_score=-1.0,
    )

    assert results
    assert {item.patient_id for item in results} == {"patient-a"}
    assert "b-secret" not in {item.chunk_id for item in results}
