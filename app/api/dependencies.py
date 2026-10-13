from fastapi import Depends, HTTPException, status
from pydantic_ai import Agent

from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.context import ContextBuilder
from domains.retrieval.embeddings.provider import TokenHashEmbeddingProvider
from domains.retrieval.errors import ConfigurationError
from domains.retrieval.models import AccessScope
from domains.retrieval.service import RAGEngine
from domains.retrieval.store.pgvector_store import PgVectorEvidenceStore
from shared.config import RAGSettings
from domains.map_agent import map_agent


def get_settings() -> RAGSettings:
    try:
        return RAGSettings.from_env()
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service configuration is unavailable.",
        ) from error


def get_access_scope(settings: RAGSettings = Depends(get_settings)) -> AccessScope:
    return AccessScope(
        subject_id=settings.demo_subject_id,
        allowed_patient_ids=settings.allowed_patient_ids,
        role="local-demo",
        purpose="synthetic-course-demo",
    )


def get_rag_engine(settings: RAGSettings = Depends(get_settings)) -> RAGEngine:
    try:
        return RAGEngine(
            embedder=TokenHashEmbeddingProvider(
                model_id=settings.embedding_model_id,
                revision=settings.embedding_revision,
                dimension=settings.embedding_dimension,
            ),
            store=PgVectorEvidenceStore(
                settings.database_url,
                chunks_table=settings.chunks_table,
                metadata_table=settings.metadata_table,
            ),
            context_builder=ContextBuilder(settings.context_char_budget),
            answerer=ExtractiveDraftAnswerer(),
            dataset_id=settings.dataset_id,
            index_version=settings.index_version,
            default_top_k=settings.top_k,
            min_score=settings.min_score,
        )
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service configuration is unavailable.",
        ) from error


def get_conversational_agent() -> Agent:
    return map_agent

