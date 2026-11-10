from collections.abc import Callable

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, field_validator

from api.dependencies import get_rag_engine, require_admin
from api.observability import RequestFailure
from application import telemetry
from domains.observability import ErrorClass
from domains.retrieval.errors import (
    ConfigurationError,
    DatabaseUnavailableError,
    IndexCompatibilityError,
)
from domains.retrieval.models import RAGResponse, RetrievalRequest, SearchResult
from domains.retrieval.service import RAGEngine

# Admins only, on every route here: the request names any patient, so a patient session
# must not reach it. Set on the router, so a new route cannot forget it.
router = APIRouter(prefix="/rag", tags=["RAG"], dependencies=[Depends(require_admin)])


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
    rag_engine: RAGEngine = Depends(get_rag_engine)
) -> RAGResponse:
    return _run(rag_engine.query, request)


@router.post("/search", response_model=SearchResult, status_code=status.HTTP_200_OK)
def search_records(
    request: RAGQueryRequest,
    rag_engine: RAGEngine = Depends(get_rag_engine)
) -> SearchResult:
    """The ranked top K before the context builder, and which chunks it delivers. Used by evaluation/."""
    return _run(rag_engine.search, request)


def _run[T](call: Callable[[RetrievalRequest], T], request: RAGQueryRequest) -> T:
    telemetry.bind_patient(request.patient_id)
    try:
        return call(
            RetrievalRequest(
                prompt=request.prompt,
                patient_id=request.patient_id,
                top_k=request.top_k,
            ),
        )
    except (DatabaseUnavailableError, IndexCompatibilityError, ConfigurationError) as error:
        raise RequestFailure(error.error_class, detail="RAG evidence service is unavailable.",
                             status_code=status.HTTP_503_SERVICE_UNAVAILABLE) from error
    except Exception as error:
        # The trace ID (X-Trace-ID header and body) finds the stack in the log
        raise RequestFailure(ErrorClass.INTERNAL, detail="RAG request failed.") from error
