"""Shared, lazy RAG assembly for the API and the agent's retrieval tool."""

from functools import lru_cache

from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.context import ContextBuilder
from domains.retrieval.embeddings.minilm_query_adapter import LazyMiniLMBackend, MiniLMQueryEmbedder
from domains.retrieval.embeddings.provider import TokenHashEmbeddingProvider
from domains.retrieval.errors import AuthorizationError
from domains.retrieval.models import AccessScope, RetrievalRequest, RetrievalResult
from domains.retrieval.service import RAGEngine
from domains.retrieval.store.ingestion_adapter import IngestionEvidenceStore
from domains.retrieval.store.chunk_store import PgVectorStore
from domains.retrieval.store.ingestion_metadata import IngestionIndexMetadata
from domains.retrieval.store.pgvector_store import PgVectorEvidenceStore
from shared.config import RAGSettings


def make_access_scope(settings: RAGSettings) -> AccessScope:
    return AccessScope(
        subject_id=settings.demo_subject_id, allowed_patient_ids=settings.allowed_patient_ids,
        role="local-demo", purpose="synthetic-course-demo",
    )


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


def retrieve_patient_records(query: str, patient_id: str | None = None,
                             top_k: int = 5) -> RetrievalResult:
    settings = RAGSettings.from_env()
    scope = make_access_scope(settings)
    if patient_id is None:
        if len(scope.allowed_patient_ids) != 1:
            raise ValueError("patient_id is required when more than one patient is allowed.")
        patient_id = next(iter(scope.allowed_patient_ids))
    request = RetrievalRequest(prompt=query, patient_id=patient_id, top_k=top_k)
    if request.patient_id not in scope.allowed_patient_ids:
        raise AuthorizationError("The caller is not authorized for the requested patient.")
    return build_rag_engine(settings).retrieve(request, scope)
