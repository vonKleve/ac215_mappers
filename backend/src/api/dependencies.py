from collections.abc import Callable

from fastapi import Depends, HTTPException, status
from pydantic_ai import Agent

from agent import map_agent
from application import answer
from application.rag_config import RAGSettings
from domains.retrieval.errors import ConfigurationError
from domains.retrieval.models import RetrievalResult
from domains.retrieval.service import RAGEngine


def get_settings() -> RAGSettings:
    try:
        return RAGSettings.from_env()
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service configuration is unavailable.",
        ) from error


def get_rag_engine(settings: RAGSettings = Depends(get_settings)) -> RAGEngine:
    try:
        return answer.get_rag_engine(settings)
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service configuration is unavailable.",
        ) from error


def get_conversational_agent() -> Agent:
    return map_agent


def get_patient_directory(settings: RAGSettings = Depends(get_settings)) -> dict[str, str]:
    """{patient_id: label} for the patients in the served dataset: the only patients one can chat about."""
    try:
        return dict(answer.list_patients(settings))
    except Exception as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The patient list is unavailable (is the dataset loaded?).",
        ) from error


def get_record_retriever() -> Callable[[str, str, int], RetrievalResult]:
    """(question, patient_id, top_k) -> evidence. The API binds the patient and hands it to the agent."""
    return answer.retrieve_patient_records
