"""Shared, lazy RAG assembly for the API and the agent's retrieval tool."""

from functools import lru_cache

from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.context import ContextBuilder
from domains.retrieval.embeddings.minilm_query_adapter import LazyMiniLMBackend, MiniLMQueryEmbedder
from domains.retrieval.embeddings.provider import TokenHashEmbeddingProvider
from domains.retrieval.models import RetrievalRequest, RetrievalResult
from domains.retrieval.service import RAGEngine
from domains.retrieval.store.ingestion_adapter import IngestionEvidenceStore
from domains.retrieval.store.chunk_store import PgVectorStore
from domains.retrieval.store.ingestion_metadata import IngestionIndexMetadata
from domains.retrieval.store.pgvector_store import PgVectorEvidenceStore
from shared.config import RAGSettings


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


def retrieve_patient_records(query: str, patient_id: str,
                             top_k: int = 5) -> RetrievalResult:
    settings = RAGSettings.from_env()
    request = RetrievalRequest(prompt=query, patient_id=patient_id, top_k=top_k)

    return build_rag_engine(settings).retrieve(request)
