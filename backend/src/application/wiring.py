"""Composition root: the only place that builds concrete adapters (stores, embedders, clients).

Shared by the API (RAG engine), the agent's retrieval tool, and the ingestion use cases.
"""

import os
from functools import lru_cache

from adapters.embeddings.fastembed_embedder import FastEmbedEmbedder
from adapters.embeddings.query_embedder import FastEmbedQueryEmbedder, LazyFastEmbedBackend
from adapters.files.flag_file import FlagFile, open_flag_file
from adapters.files.upload_files import GcsUploadFiles, LocalUploadFiles, UploadFiles
from adapters.fhir.hapi_client import HapiFhirClient
from adapters.store.chunk_store import PgVectorStore
from adapters.store.ingestion_adapter import IngestionEvidenceStore
from adapters.store.ingestion_metadata import IngestionIndexMetadata
from adapters.store.passwords_store import PatientPasswordsStore
from adapters.store.uploads_store import UploadsStore
from adapters.store.usage_store import DailyUsageStore
from application.rag_config import RAGSettings
from application.settings import Settings, require_env
from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.context import ContextBuilder
from domains.retrieval.service import RAGEngine


@lru_cache(maxsize=8)
def _pg_store(database_url: str) -> PgVectorStore:
    """One store, so one reused connection, per database for the whole process."""
    return PgVectorStore(database_url)


@lru_cache(maxsize=8)
def _embedding_backend(model_id: str, dimension: int, cache_dir: str | None) -> LazyFastEmbedBackend:
    """One embedding model per process, shared by the record search (queries) and the API's
    chunk writer (documents), so the model is loaded into memory once."""
    return LazyFastEmbedBackend(model_id, dimension, cache_dir)


def api_embedding_backend(settings: RAGSettings) -> LazyFastEmbedBackend:
    return _embedding_backend(settings.embedding_model_id, settings.embedding_dimension, settings.model_cache_dir)


@lru_cache(maxsize=8)
def build_rag_engine(settings: RAGSettings) -> RAGEngine:
    backend = _pg_store(settings.database_url)
    # The configured model must match the index: IngestionIndexMetadata checks it per dataset
    metadata = IngestionIndexMetadata(backend, settings.embedding_model_id, settings.embedding_dimension)
    store = IngestionEvidenceStore(backend, metadata_loader=metadata, dimension=settings.embedding_dimension)
    embedder = FastEmbedQueryEmbedder(api_embedding_backend(settings))
    return RAGEngine(
        embedder=embedder, store=store, context_builder=ContextBuilder(settings.context_char_budget),
        answerer=ExtractiveDraftAnswerer(), dataset_id=settings.dataset_id,
        index_version=settings.index_version, default_top_k=settings.top_k, min_score=settings.min_score,
    )


# ---------- ingestion adapters ----------

def chunk_store(settings: Settings | RAGSettings) -> PgVectorStore:
    return _pg_store(settings.database_url)


def document_embedder(settings: Settings) -> FastEmbedEmbedder:
    print(f"loading embedding model {settings.embedding_model} ...")
    return FastEmbedEmbedder(settings.embedding_model, settings.model_cache_dir)


def hapi_client(settings: Settings) -> HapiFhirClient:
    return HapiFhirClient(settings.hapi_url)


# ---------- API adapters ----------

API_HAPI_TIMEOUT_S = 15   # a user waits on each request; the ingestion client waits minutes for uploads


@lru_cache(maxsize=1)
def api_hapi_client() -> HapiFhirClient:
    """The API's HAPI client (application/records.py), one per process so connections are reused."""
    require_env(["FHIR_SERVER_URL"])
    return HapiFhirClient(os.environ["FHIR_SERVER_URL"], timeout_s=API_HAPI_TIMEOUT_S)


UPLOAD_HAPI_TIMEOUT_S = 300   # a patient's upload is one transaction of up to thousands of resources


@lru_cache(maxsize=1)
def api_upload_hapi_client() -> HapiFhirClient:
    """The HAPI client for uploads and deletes: the same server, a longer timeout."""
    require_env(["FHIR_SERVER_URL"])
    return HapiFhirClient(os.environ["FHIR_SERVER_URL"], timeout_s=UPLOAD_HAPI_TIMEOUT_S)


def api_uploads_store(settings: RAGSettings) -> UploadsStore:
    return _uploads_store(settings.database_url)


@lru_cache(maxsize=8)
def _uploads_store(database_url: str) -> UploadsStore:
    return UploadsStore(_pg_store(database_url))


@lru_cache(maxsize=1)
def api_upload_files() -> UploadFiles:
    """The uploaded files: the UPLOADS_BUCKET bucket in the cloud, else the UPLOADS_DIR folder
    (default data/uploads, a volume in Compose)."""
    bucket = os.environ.get("UPLOADS_BUCKET", "").strip()
    if bucket:
        return GcsUploadFiles(bucket)
    return LocalUploadFiles(os.environ.get("UPLOADS_DIR", "").strip() or "data/uploads")


@lru_cache(maxsize=1)
def api_flag_file() -> FlagFile | None:
    """The feature flag file named by FEATURE_FLAGS; None when it is unset, so every flag takes
    its default. One per process, so the GCS client is created once."""
    location = os.environ.get("FEATURE_FLAGS", "").strip()
    return open_flag_file(location) if location else None


@lru_cache(maxsize=1)
def api_usage_store() -> DailyUsageStore:
    """The daily question counter, in the same database as the records."""
    require_env(["DATABASE_URL"])
    return DailyUsageStore(_pg_store(os.environ["DATABASE_URL"]))


@lru_cache(maxsize=1)
def api_passwords_store() -> PatientPasswordsStore:
    """The patients' own password hashes, in the same database as the records."""
    require_env(["DATABASE_URL"])
    return PatientPasswordsStore(_pg_store(os.environ["DATABASE_URL"]))
