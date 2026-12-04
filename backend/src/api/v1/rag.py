from collections.abc import Callable

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, field_validator

from api.dependencies import get_rag_engine, get_settings, require_admin
from api.observability import RequestFailure
from application import record_chunks, telemetry
from application.rag_config import RAGSettings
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


# The records an answer cited: "Type/id" as MAP cites them, or bare FHIR IDs
class RecordChunksRequest(BaseModel):
    patient_id: str = Field(min_length=1)
    record_ids: list[str] = Field(min_length=1, max_length=200)

    @field_validator("patient_id")
    @classmethod
    def reject_blank_patient(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @field_validator("record_ids")
    @classmethod
    def reject_blank_ids(cls, values: list[str]) -> list[str]:
        stripped = [value.strip() for value in values]
        if not all(stripped):
            raise ValueError("record IDs must not be blank")
        return stripped


class RecordChunk(BaseModel):
    record_id: str   # as asked
    chunk_id: str
    text: str


class RecordChunksResponse(BaseModel):
    dataset_id: str            # the dataset the record search reads
    chunks: list[RecordChunk]  # one per record that has a chunk; the others are left out


@router.post("/chunks", response_model=RecordChunksResponse, status_code=status.HTTP_200_OK)
def chunks_of_records(
    request: RecordChunksRequest,
    settings: RAGSettings = Depends(get_settings)
) -> RecordChunksResponse:
    # The chunk text of cited records, for the Tier 2 judge in evaluation/: the record's own chunk,
    # or else a chunk that holds it. Only this patient's chunks, in the dataset the search reads.
    telemetry.bind_patient(request.patient_id)
    try:
        dataset_id, chunks = record_chunks.chunks_for_records(settings, request.patient_id, request.record_ids)
    except DatabaseUnavailableError as error:
        raise RequestFailure(error.error_class, detail="RAG evidence service is unavailable.",
                             status_code=status.HTTP_503_SERVICE_UNAVAILABLE) from error
    except Exception as error:
        raise RequestFailure(ErrorClass.INTERNAL, detail="RAG request failed.") from error
    return RecordChunksResponse(dataset_id=dataset_id,
                                chunks=[RecordChunk(record_id=c.record_id, chunk_id=c.chunk_id, text=c.text)
                                        for c in chunks])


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
