from fastapi import Depends, HTTPException, status
from pydantic_ai import Agent

from agent import map_agent
from application import answer
from application.rag_config import RAGSettings
from domains.retrieval.errors import ConfigurationError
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

