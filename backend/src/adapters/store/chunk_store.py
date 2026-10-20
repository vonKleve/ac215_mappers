"""ChunkStore backed by Postgres + pgvector (the `ehr_db` database).

Tables:
  chunks          one row per chunk, with its embedding
  chunk_datasets  one row per indexed dataset: which embedding model, how many chunks, when

Search is exact (no approximate vector index): every query is limited to one
patient's rows via the patient_id index, a few thousand at most, so an exact scan
is fast. An approximate index combined with a patient filter can silently return
fewer than k results.
"""
from collections.abc import Sequence

import numpy as np
import psycopg
from pgvector.psycopg import register_vector

from domains.retrieval.chunks import Chunk, RetrievedChunk
from domains.retrieval.store.base import ChunkStore, DatasetInfo

COLUMNS = "id, patient_id, resource_type, date, text, source_ids, dataset"


class PgVectorStore(ChunkStore):
    def __init__(self, database_url: str):
        self.database_url = database_url

    def _connect(self, vectors: bool = True) -> psycopg.Connection:
        conn = psycopg.connect(self.database_url, autocommit=True)
        if vectors:
            register_vector(conn)   # lets numpy arrays be sent/received as `vector`
        return conn

    # ---------- writing ----------

    def ensure_schema(self, dim: int) -> None:
        with self._connect(vectors=False) as conn:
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
                    id            TEXT PRIMARY KEY,
                    patient_id    TEXT NOT NULL,
                    resource_type TEXT NOT NULL,
                    date          DATE,
                    text          TEXT NOT NULL,
                    source_ids    TEXT[] NOT NULL,
                    dataset       TEXT NOT NULL,
                    embedding     vector({dim}) NOT NULL
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS chunks_patient_idx ON chunks (patient_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS chunks_dataset_idx ON chunks (dataset)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS chunk_datasets (
                    dataset         TEXT PRIMARY KEY,
                    embedding_model TEXT NOT NULL,
                    chunk_count     INTEGER NOT NULL,
                    indexed_at      TIMESTAMPTZ NOT NULL DEFAULT now()
                )""")

    def upsert(self, chunks: Sequence[Chunk], embeddings: Sequence[np.ndarray]) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have the same length")
        rows = [(c.id, c.patient_id, c.resource_type, c.date, c.text, c.source_ids,
                 c.dataset, np.asarray(e, dtype=np.float32))
                for c, e in zip(chunks, embeddings)]
        with self._connect() as conn, conn.cursor() as cur:
            cur.executemany(f"""
                INSERT INTO chunks ({COLUMNS}, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    patient_id = EXCLUDED.patient_id, resource_type = EXCLUDED.resource_type,
                    date = EXCLUDED.date, text = EXCLUDED.text, source_ids = EXCLUDED.source_ids,
                    dataset = EXCLUDED.dataset, embedding = EXCLUDED.embedding""", rows)

    def existing_ids(self, dataset: str) -> set[str]:
        with self._connect(vectors=False) as conn:
            return {r[0] for r in conn.execute(
                "SELECT id FROM chunks WHERE dataset = %s", (dataset,))}

    def delete_dataset(self, dataset: str) -> int:
        with self._connect(vectors=False) as conn:
            n = conn.execute("DELETE FROM chunks WHERE dataset = %s", (dataset,)).rowcount
            conn.execute("DELETE FROM chunk_datasets WHERE dataset = %s", (dataset,))
            return n

    def record_dataset(self, dataset: str, embedding_model: str) -> DatasetInfo:
        with self._connect(vectors=False) as conn:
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
        with self._connect(vectors=False) as conn:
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
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [RetrievedChunk(**_row(r[:-1]), distance=float(r[-1])) for r in rows]

    def get(self, ids: Sequence[str]) -> list[Chunk]:
        with self._connect(vectors=False) as conn:
            rows = conn.execute(f"SELECT {COLUMNS} FROM chunks WHERE id = ANY(%s)",
                                (list(ids),)).fetchall()
        by_id = {r[0]: Chunk(**_row(r)) for r in rows}
        return [by_id[i] for i in ids if i in by_id]

    def list_patients(self, dataset: str | None = None) -> list[tuple[str, str]]:
        sql = "SELECT patient_id, text FROM chunks WHERE resource_type = 'Patient'"
        params: list = []
        if dataset is not None:
            sql += " AND dataset = %s"
            params.append(dataset)
        with self._connect(vectors=False) as conn:
            return [(r[0], r[1]) for r in conn.execute(sql + " ORDER BY text", params)]

    def stats(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        with self._connect(vectors=False) as conn:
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
