"""ChunkStore backed by Postgres + pgvector (the `ehr_db` database).

Tables:
  chunks          one row per chunk, with its embedding, keyed by (dataset, id): datasets that
                  share patients (a candidate index next to the live one) keep their own rows
  chunk_datasets  one row per indexed dataset: which embedding model, how many chunks, when

Search is exact (no approximate vector index): every query is limited to one
patient's rows via the patient_id index, a few thousand at most, so an exact scan
is fast. An approximate index combined with a patient filter can silently return
fewer than k results.
"""
import logging
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

import numpy as np
import psycopg
from pgvector.psycopg import register_vector

from domains.observability import log_event
from domains.retrieval.chunks import Chunk, RetrievedChunk
from domains.retrieval.store.base import ChunkStore, DatasetInfo

logger = logging.getLogger(__name__)
COLUMNS = "id, patient_id, resource_type, date, text, source_ids, dataset"


class PgVectorStore(ChunkStore):
    """One connection per store, opened on first use and reused by every call.

    Threads may share it: psycopg runs one statement at a time on a connection, and with
    autocommit no transaction spans two calls. A closed or broken connection is replaced
    on the next call.
    """

    def __init__(self, database_url: str):
        self.database_url = database_url
        self._conn: psycopg.Connection | None = None
        self._vectors_registered = False
        self._lock = threading.Lock()

    @contextmanager
    def connection(self, vectors: bool = True) -> Iterator[psycopg.Connection]:
        """The shared connection; leaving the `with` block keeps it open."""
        with self._lock:
            if self._conn is None or self._conn.closed:   # a broken connection is closed too
                self._conn = psycopg.connect(self.database_url, autocommit=True, connect_timeout=5)
                self._vectors_registered = False
            if vectors and not self._vectors_registered:
                # Lets numpy arrays be sent/received as `vector`; needs the extension, so
                # ensure_schema (which creates it) asks for vectors=False
                register_vector(self._conn)
                self._vectors_registered = True
            conn = self._conn
        yield conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # ---------- writing ----------

    def ensure_schema(self, dim: int) -> None:
        with self.connection(vectors=False) as conn:
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            existing = conn.execute(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = to_regclass('chunks') AND attname = 'embedding'").fetchone()
            if existing and existing[0] != dim:
                raise RuntimeError(
                    f"Table 'chunks' stores {existing[0]}-dim embeddings but the current model "
                    f"produces {dim}. Drop it first (DROP TABLE chunks, chunk_datasets;) "
                    f"and re-index.")
            conn.execute(f"""
                CREATE TABLE IF NOT EXISTS chunks (
                    id            TEXT NOT NULL,
                    patient_id    TEXT NOT NULL,
                    resource_type TEXT NOT NULL,
                    date          DATE,
                    text          TEXT NOT NULL,
                    source_ids    TEXT[] NOT NULL,
                    dataset       TEXT NOT NULL,
                    embedding     vector({dim}) NOT NULL,
                    CONSTRAINT chunks_pkey PRIMARY KEY (dataset, id)
                )""")
            self._key_chunks_by_dataset(conn)
            conn.execute("CREATE INDEX IF NOT EXISTS chunks_patient_idx ON chunks (patient_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS chunks_dataset_idx ON chunks (dataset)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS chunk_datasets (
                    dataset         TEXT PRIMARY KEY,
                    embedding_model TEXT NOT NULL,
                    chunk_count     INTEGER NOT NULL,
                    indexed_at      TIMESTAMPTZ NOT NULL DEFAULT now()
                )""")

    @staticmethod
    def _key_chunks_by_dataset(conn: psycopg.Connection) -> None:
        """A table made before the key was (dataset, id) is keyed by id alone, so indexing a dataset
        that shares patients with another takes over the other's rows. Switch its key, once: its
        IDs are unique, so they stay unique within each dataset."""
        key = [row[0] for row in conn.execute("""
            SELECT a.attname FROM pg_index i
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE i.indrelid = 'chunks'::regclass AND i.indisprimary""")]
        if key == ["id"]:
            conn.execute("ALTER TABLE chunks DROP CONSTRAINT chunks_pkey, "
                         "ADD CONSTRAINT chunks_pkey PRIMARY KEY (dataset, id)")
            log_event(logger, logging.INFO, "chunk_key_changed", "The chunks table is now keyed by (dataset, id)")

    def upsert(self, chunks: Sequence[Chunk], embeddings: Sequence[np.ndarray]) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have the same length")
        rows = [(c.id, c.patient_id, c.resource_type, c.date, c.text, c.source_ids,
                 c.dataset, np.asarray(e, dtype=np.float32))
                for c, e in zip(chunks, embeddings)]
        # The conflict names the key, not its columns, so the insert also works on a table still
        # keyed by id alone: the app writes sign-ups and uploads before the next ingestion run
        # switches the key (_key_chunks_by_dataset)
        with self.connection() as conn, conn.cursor() as cur:
            cur.executemany(f"""
                INSERT INTO chunks ({COLUMNS}, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT ON CONSTRAINT chunks_pkey DO UPDATE SET
                    patient_id = EXCLUDED.patient_id, resource_type = EXCLUDED.resource_type,
                    date = EXCLUDED.date, text = EXCLUDED.text, source_ids = EXCLUDED.source_ids,
                    dataset = EXCLUDED.dataset, embedding = EXCLUDED.embedding""", rows)

    def existing_ids(self, dataset: str) -> set[str]:
        with self.connection(vectors=False) as conn:
            return {r[0] for r in conn.execute(
                "SELECT id FROM chunks WHERE dataset = %s", (dataset,))}

    def patient_chunk_texts(self, patient_id: str, dataset: str) -> dict[str, str]:
        """id -> text of one patient's chunks in one dataset, to re-index only what changed."""
        with self.connection(vectors=False) as conn:
            return {r[0]: r[1] for r in conn.execute(
                "SELECT id, text FROM chunks WHERE patient_id = %s AND dataset = %s", (patient_id, dataset))}

    def delete_ids(self, dataset: str, ids: Sequence[str]) -> int:
        """Deletes these chunks of one dataset; another dataset's chunks with the same IDs stay."""
        if not ids:
            return 0
        with self.connection(vectors=False) as conn:
            return conn.execute("DELETE FROM chunks WHERE dataset = %s AND id = ANY(%s)",
                                (dataset, list(ids))).rowcount

    def delete_dataset(self, dataset: str) -> int:
        with self.connection(vectors=False) as conn:
            n = conn.execute("DELETE FROM chunks WHERE dataset = %s", (dataset,)).rowcount
            conn.execute("DELETE FROM chunk_datasets WHERE dataset = %s", (dataset,))
            return n

    def record_dataset(self, dataset: str, embedding_model: str) -> DatasetInfo:
        with self.connection(vectors=False) as conn:
            row = conn.execute("""
                INSERT INTO chunk_datasets (dataset, embedding_model, chunk_count, indexed_at)
                VALUES (%s, %s, (SELECT count(*) FROM chunks WHERE dataset = %s), now())
                ON CONFLICT (dataset) DO UPDATE SET
                    embedding_model = EXCLUDED.embedding_model,
                    chunk_count = EXCLUDED.chunk_count, indexed_at = now()
                RETURNING dataset, embedding_model, chunk_count, indexed_at::text""",
                (dataset, embedding_model, dataset)).fetchone()
            return DatasetInfo(*row)

    def dataset_info(self, dataset: str) -> DatasetInfo | None:
        with self.connection(vectors=False) as conn:
            if conn.execute("SELECT to_regclass('chunk_datasets')").fetchone()[0] is None:
                return None
            row = conn.execute(
                "SELECT dataset, embedding_model, chunk_count, indexed_at::text "
                "FROM chunk_datasets WHERE dataset = %s", (dataset,)).fetchone()
            return DatasetInfo(*row) if row else None

    # ---------- reading ----------

    def search(self, patient_id: str, query_embedding: np.ndarray, k: int = 5,
               resource_types: Sequence[str] | None = None,
               dataset: str | None = None) -> list[RetrievedChunk]:
        if not patient_id:
            raise ValueError("patient_id is required: retrieval is always scoped to one patient")
        if dataset == "":
            raise ValueError("dataset must be a dataset name, or None to search every dataset")
        q = np.asarray(query_embedding, dtype=np.float32)
        sql = f"SELECT {COLUMNS}, embedding <=> %s AS distance FROM chunks WHERE patient_id = %s"
        params: list = [q, patient_id]
        if resource_types:
            sql += " AND resource_type = ANY(%s)"
            params.append(list(resource_types))
        if dataset is not None:
            # Filtered in WHERE, so top-k is taken from this dataset's rows only
            sql += " AND dataset = %s"
            params.append(dataset)
        sql += " ORDER BY distance LIMIT %s"
        params.append(k)
        with self.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [RetrievedChunk(**_row(r[:-1]), distance=float(r[-1])) for r in rows]

    def get(self, ids: Sequence[str]) -> list[Chunk]:
        with self.connection(vectors=False) as conn:
            rows = conn.execute(f"SELECT {COLUMNS} FROM chunks WHERE id = ANY(%s)",
                                (list(ids),)).fetchall()
        by_id = {r[0]: Chunk(**_row(r)) for r in rows}
        return [by_id[i] for i in ids if i in by_id]

    # record ID -> (chunk ID, text) of the chunk that holds the record, for the Tier 2 judge: the
    # record's own chunk, or else a chunk that lists it in source_ids (e.g. a lab history).
    # Records with no chunk of this patient and dataset are left out.
    def record_chunks(self, patient_id: str, dataset: str, record_ids: Sequence[str]) -> dict[str, tuple[str, str]]:
        if not patient_id:
            raise ValueError("patient_id is required: chunks are always read for one patient")
        # One row per record: its own chunk first, then the lowest chunk ID, so the choice is stable
        sql = """
            SELECT DISTINCT ON (r.record_id) r.record_id, c.id, c.text
            FROM unnest(%s::text[]) AS r(record_id)
            JOIN chunks c ON c.patient_id = %s AND c.dataset = %s
                         AND (c.id = r.record_id OR r.record_id = ANY(c.source_ids))
            ORDER BY r.record_id, (c.id = r.record_id) DESC, c.id"""
        with self.connection(vectors=False) as conn:
            rows = conn.execute(sql, (list(record_ids), patient_id, dataset)).fetchall()
        return {record_id: (chunk_id, text) for record_id, chunk_id, text in rows}

    def list_patients(self, dataset: str | None = None) -> list[tuple[str, str]]:
        sql = "SELECT patient_id, text FROM chunks WHERE resource_type = 'Patient'"
        params: list = []
        if dataset is not None:
            sql += " AND dataset = %s"
            params.append(dataset)
        with self.connection(vectors=False) as conn:
            return [(r[0], r[1]) for r in conn.execute(sql + " ORDER BY text", params)]

    def stats(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        with self.connection(vectors=False) as conn:
            if conn.execute("SELECT to_regclass('chunks')").fetchone()[0] is None:
                return out
            for dataset, rtype, n in conn.execute(
                    "SELECT dataset, resource_type, count(*) FROM chunks "
                    "GROUP BY 1, 2 ORDER BY 1, 3 DESC"):
                out.setdefault(dataset, {})[rtype] = n
        return out


def _row(r) -> dict:
    keys = [c.strip() for c in COLUMNS.split(",")]
    return dict(zip(keys, r))
