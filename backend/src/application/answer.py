"""RAG use cases: answer a patient question, retrieve a patient's records (the agent's search
tool), and list the patients the app serves."""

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


def list_patients(settings: RAGSettings | None = None) -> list[tuple[str, str]]:
    """(patient_id, label) for every patient in the dataset the RAG engine serves (RAG_DATASET_ID).

    The label comes from the patient's Patient chunk, e.g. "Bryant Mosciski, gender male, born ...".
    """
    settings = settings or RAGSettings.from_env()
    return [(patient_id, text.removeprefix("Patient: "))
            for patient_id, text in wiring.chunk_store(settings).list_patients(dataset=settings.dataset_id)]
