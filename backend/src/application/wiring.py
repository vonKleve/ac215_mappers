"""Composition root: the only place that builds concrete adapters (stores, embedders, clients).

Shared by the API (RAG engine), the agent's retrieval tool, and the ingestion use cases.
"""

from functools import lru_cache

from adapters.embeddings.fastembed_embedder import FastEmbedEmbedder
from adapters.embeddings.minilm_query_adapter import LazyMiniLMBackend, MiniLMQueryEmbedder
from adapters.embeddings.provider import TokenHashEmbeddingProvider
from adapters.fhir.hapi_client import HapiFhirClient
from adapters.store.chunk_store import PgVectorStore
from adapters.store.ingestion_adapter import IngestionEvidenceStore
from adapters.store.ingestion_metadata import IngestionIndexMetadata
from adapters.store.pgvector_store import PgVectorEvidenceStore
from application.rag_config import RAGSettings
from application.settings import Settings
from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.context import ContextBuilder
from domains.retrieval.service import RAGEngine


@lru_cache(maxsize=8)
def build_rag_engine(settings: RAGSettings) -> RAGEngine:
    if settings.backend == "ingestion":
        backend = PgVectorStore(settings.database_url)
        store = IngestionEvidenceStore(backend, metadata_loader=IngestionIndexMetadata(backend))
        embedder = MiniLMQueryEmbedder(LazyMiniLMBackend(settings.model_cache_dir))
    else:
        store = PgVectorEvidenceStore(settings.database_url, chunks_table=settings.chunks_table,
                                      metadata_table=settings.metadata_table)
        embedder = TokenHashEmbeddingProvider(model_id=settings.embedding_model_id,
                                               revision=settings.embedding_revision,
                                               dimension=settings.embedding_dimension)
    return RAGEngine(
        embedder=embedder, store=store, context_builder=ContextBuilder(settings.context_char_budget),
        answerer=ExtractiveDraftAnswerer(), dataset_id=settings.dataset_id,
        index_version=settings.index_version, default_top_k=settings.top_k, min_score=settings.min_score,
    )


# ---------- ingestion adapters ----------

def chunk_store(settings: Settings) -> PgVectorStore:
    return PgVectorStore(settings.database_url)


def document_embedder(settings: Settings) -> FastEmbedEmbedder:
    print(f"loading embedding model {settings.embedding_model} ...")
    return FastEmbedEmbedder(settings.embedding_model, settings.model_cache_dir)


def hapi_client(settings: Settings) -> HapiFhirClient:
    return HapiFhirClient(settings.hapi_url)
