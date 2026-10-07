import os

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from domains.retrieval.service import QueryResult, RAGEngine

router = APIRouter(prefix="/rag", tags=["RAG"])

class RAGQueryRequest(BaseModel):
    prompt: str
    patient_id: str | None = None

def get_rag_engine() -> RAGEngine:
    """Dependency Injection for RAGEngine"""
    db_url = os.getenv(
        "DATABASE_URL",
        "postgresql://postgres:mysecretpassword@rag-postgres:5432/ehr_db"
    )
    return RAGEngine(db_url=db_url)


@router.post("/query", response_model=QueryResult, status_code=status.HTTP_200_OK)
def ask_rag(
    request: RAGQueryRequest,
    rag_engine: RAGEngine = Depends(get_rag_engine)
) -> QueryResult:
    try:
        return rag_engine.query(prompt=request.prompt, patient_id=request.patient_id)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )
