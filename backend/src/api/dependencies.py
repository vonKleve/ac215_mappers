from fastapi import Depends, HTTPException, status
from pydantic_ai import Agent

from agent import map_agent
from domains.retrieval.errors import ConfigurationError
from domains.retrieval.runtime import build_rag_engine
from domains.retrieval.service import RAGEngine
from shared.config import RAGSettings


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
        return build_rag_engine(settings)
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service configuration is unavailable.",
        ) from error


def get_conversational_agent() -> Agent:
    return map_agent

