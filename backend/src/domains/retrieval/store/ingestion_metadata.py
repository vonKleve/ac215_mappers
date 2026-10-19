"""Map Eric's persisted DatasetInfo to the RAG contract without inventing versions.

Only the SQL vector-dimension check is additional. Search and dataset metadata
access themselves remain owned by Eric's PgVectorStore.
"""

import psycopg

from domains.retrieval.errors import IndexCompatibilityError
from domains.retrieval.models import IndexMetadata
from domains.retrieval.store.chunk_store import PgVectorStore


class IngestionIndexMetadata:
    def __init__(self, store: PgVectorStore) -> None:
        self._store = store

    def __call__(self, dataset_id: str, index_version: str) -> IndexMetadata:
        if not dataset_id.strip() or index_version != "unrecorded":
            raise IndexCompatibilityError("The ingestion schema has no independently recorded index version.")
        info = self._store.dataset_info(dataset_id)
        if (info is None or info.dataset != dataset_id
                or info.embedding_model != "sentence-transformers/all-MiniLM-L6-v2"):
            raise IndexCompatibilityError("The dataset is missing or uses a different embedding model.")
        with psycopg.connect(self._store.database_url, connect_timeout=5) as connection:
            dimension = connection.execute(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = to_regclass('chunks') AND attname = 'embedding' "
                "AND atttypid = to_regtype('vector') AND NOT attisdropped",
            ).fetchone()
        if dimension is None or dimension[0] != 384:
            raise IndexCompatibilityError("The stored vector dimension must be 384.")
        return IndexMetadata(
            model_id=info.embedding_model, revision="unrecorded", dimension=dimension[0],
            normalization="unrecorded", metric="cosine", chunking_version="unrecorded",
            dataset_id=dataset_id, index_version="unrecorded",
        )
