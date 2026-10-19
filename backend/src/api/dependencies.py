from fastapi import Depends, HTTPException, status
from pydantic_ai import Agent

from agent import map_agent
from domains.retrieval.errors import ConfigurationError
from domains.retrieval.models import AccessScope
from domains.retrieval.runtime import build_rag_engine, make_access_scope
from domains.retrieval.service import RAGEngine
from domains.retrieval.store.chunk_store import PgVectorStore
from shared.config import RAGSettings


def get_settings() -> RAGSettings:
    try:
        return RAGSettings.from_env()
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service configuration is unavailable.",
        ) from error


def get_access_scope(settings: RAGSettings = Depends(get_settings)) -> AccessScope:
    return make_access_scope(settings)


def get_rag_engine(settings: RAGSettings = Depends(get_settings)) -> RAGEngine:
    try:
        return build_rag_engine(settings)
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service configuration is unavailable.",
        ) from error


def get_conversational_agent() -> Agent:
    return map_agent


def get_patient_labels(settings: RAGSettings = Depends(get_settings)) -> dict[str, str]:
    """Readable patient labels ("Bryant Mosciski, gender male, born ...") from the Patient chunks.

    Only a convenience for the patient picker: if the store can't be read, callers fall back to IDs.
    """
    try:
        return {patient_id: text.removeprefix("Patient: ")
                for patient_id, text in PgVectorStore(settings.database_url).list_patients()}
    except Exception:
        return {}

