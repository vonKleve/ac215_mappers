"""PgVectorStore against a real Postgres with pgvector: chunks are keyed by (dataset, id), so a
dataset that shares patients with another (a candidate index next to the live one) never takes
over the other's rows, and a table made with the old key (id alone) is switched once.

Needs MAP_TEST_DATABASE_URL, e.g. CI's Postgres service, or locally the Compose one:
    MAP_TEST_DATABASE_URL=postgresql://postgres:mysecretpassword@localhost:5433/ehr_db
Each test creates a database of its own on that server and drops it, so the server's own databases
are untouched. (A schema of its own isn't enough: the store's unqualified `chunks` would find the
server's public.chunks while the test's schema has none.)
"""
import os
import uuid
from collections.abc import Iterator

import numpy as np
import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from adapters.store.chunk_store import PgVectorStore
from domains.retrieval.chunks import Chunk

DATABASE_URL = os.environ.get("MAP_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="MAP_TEST_DATABASE_URL is not set (Postgres with pgvector)")

PATIENT = "p-1"
DIM = 3
# The table as ensure_schema created it before the key was (dataset, id)
OLD_TABLE = f"""
    CREATE TABLE chunks (
        id TEXT PRIMARY KEY, patient_id TEXT NOT NULL, resource_type TEXT NOT NULL, date DATE,
        text TEXT NOT NULL, source_ids TEXT[] NOT NULL, dataset TEXT NOT NULL,
        embedding vector({DIM}) NOT NULL)"""


@pytest.fixture
def database_url() -> Iterator[str]:
    """A connection string to a new, empty database with pgvector, dropped after the test."""
    name = f"test_chunks_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    url = make_conninfo(DATABASE_URL, dbname=name)
    try:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        yield url
    finally:
        with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
def store(database_url: str) -> Iterator[PgVectorStore]:
    store = PgVectorStore(database_url)
    yield store
    store.close()


def chunk(dataset: str, text: str, chunk_id: str = "obs-1") -> Chunk:
    return Chunk(id=chunk_id, patient_id=PATIENT, resource_type="Observation", text=text,
                 source_ids=[chunk_id], dataset=dataset)


def vector(*values: float) -> np.ndarray:
    return np.array(values, dtype=np.float32)


def key_columns(url: str) -> list[str]:
    with psycopg.connect(url) as conn:
        return sorted(row[0] for row in conn.execute("""
            SELECT a.attname FROM pg_index i
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE i.indrelid = 'chunks'::regclass AND i.indisprimary"""))


def texts(store: PgVectorStore, dataset: str) -> list[str]:
    return [c.text for c in store.search(PATIENT, vector(1, 0, 0), k=10, dataset=dataset)]


def test_a_new_table_is_keyed_by_dataset_and_id(store: PgVectorStore, database_url: str) -> None:
    store.ensure_schema(DIM)

    assert key_columns(database_url) == ["dataset", "id"]


def test_two_datasets_with_the_same_patient_keep_their_own_chunks(store: PgVectorStore) -> None:
    store.ensure_schema(DIM)
    store.upsert([chunk("live", "HbA1c 6.8 %")], [vector(1, 0, 0)])

    store.upsert([chunk("candidate", "HbA1c 6.8 % (re-chunked)")], [vector(0, 1, 0)])

    assert texts(store, "live") == ["HbA1c 6.8 %"]
    assert texts(store, "candidate") == ["HbA1c 6.8 % (re-chunked)"]
    assert store.existing_ids("live") == store.existing_ids("candidate") == {"obs-1"}
    assert store.record_dataset("live", "m").chunk_count == 1


def test_indexing_a_chunk_again_updates_it_in_its_dataset(store: PgVectorStore) -> None:
    store.ensure_schema(DIM)
    store.upsert([chunk("live", "old text")], [vector(1, 0, 0)])

    store.upsert([chunk("live", "new text")], [vector(0, 1, 0)])

    assert texts(store, "live") == ["new text"]


def test_deleting_chunks_stays_in_their_dataset(store: PgVectorStore) -> None:
    store.ensure_schema(DIM)
    store.upsert([chunk("live", "a"), chunk("candidate", "b")], [vector(1, 0, 0), vector(1, 0, 0)])

    assert store.delete_ids("candidate", ["obs-1"]) == 1

    assert texts(store, "live") == ["a"]
    assert texts(store, "candidate") == []


def test_a_table_keyed_by_id_alone_is_switched_and_keeps_its_rows(store: PgVectorStore, database_url: str) -> None:
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(OLD_TABLE)
    store.upsert([chunk("live", "HbA1c 6.8 %")], [vector(1, 0, 0)])

    store.ensure_schema(DIM)
    store.ensure_schema(DIM)          # a second run finds the new key and changes nothing

    assert key_columns(database_url) == ["dataset", "id"]
    store.upsert([chunk("candidate", "re-chunked")], [vector(0, 1, 0)])
    assert texts(store, "live") == ["HbA1c 6.8 %"]
    assert texts(store, "candidate") == ["re-chunked"]


def test_the_app_can_write_before_the_key_is_switched(store: PgVectorStore, database_url: str) -> None:
    # The app deploys before the next ingestion run switches the cloud's table: sign-ups and
    # uploads must still be written, with the old key's behavior until then
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(OLD_TABLE)

    store.upsert([chunk("live", "old text")], [vector(1, 0, 0)])
    store.upsert([chunk("live", "new text")], [vector(0, 1, 0)])

    assert texts(store, "live") == ["new text"]
    assert key_columns(database_url) == ["id"]
