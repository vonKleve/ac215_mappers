import logging
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from app.api.dependencies import get_access_scope, get_rag_engine
from domains.retrieval.errors import (
    AuthorizationError,
    ConfigurationError,
    DatabaseUnavailableError,
    IndexCompatibilityError,
)
from domains.retrieval.models import AccessScope, RAGResponse, RetrievalRequest
from domains.retrieval.service import RAGEngine

router = APIRouter(prefix="/rag", tags=["RAG"])
logger = logging.getLogger(__name__)


class RAGQueryRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    patient_id: str = Field(min_length=1)
    top_k: int | None = Field(default=None, ge=1, le=20)

    @field_validator("prompt", "patient_id")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


@router.post("/query", response_model=RAGResponse, status_code=status.HTTP_200_OK)
def ask_rag(
    request: RAGQueryRequest,
    rag_engine: RAGEngine = Depends(get_rag_engine),
    access_scope: AccessScope = Depends(get_access_scope),
) -> RAGResponse:
    try:
        return rag_engine.query(
            RetrievalRequest(
                prompt=request.prompt,
                patient_id=request.patient_id,
                top_k=request.top_k,
            ),
            access_scope,
        )
    except AuthorizationError as error:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to the requested patient is not allowed.",
        ) from error
    except (DatabaseUnavailableError, IndexCompatibilityError, ConfigurationError) as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG evidence service is unavailable.",
        ) from error
    except Exception as error:
        request_id = str(uuid4())
        logger.exception("Unexpected RAG request failure request_id=%s", request_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="RAG request failed.",
            headers={"X-Request-ID": request_id},
        ) from error
