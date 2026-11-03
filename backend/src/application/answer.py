"""RAG use cases: answer a patient question, and retrieve a patient's records (the agent's search
tool)."""

from application import wiring
from application.rag_config import RAGSettings
from domains.retrieval.models import RAGResponse, RetrievalRequest, RetrievalResult
from domains.retrieval.service import RAGEngine


def get_rag_engine(settings: RAGSettings | None = None) -> RAGEngine:
    return wiring.build_rag_engine(settings or RAGSettings.from_env())


def answer(request: RetrievalRequest) -> RAGResponse:
    return get_rag_engine().query(request)


def retrieve_patient_records(query: str, patient_id: str,
                             top_k: int = 5) -> RetrievalResult:
    settings = RAGSettings.from_env()
    request = RetrievalRequest(prompt=query, patient_id=patient_id, top_k=top_k)

    return wiring.build_rag_engine(settings).retrieve(request)

