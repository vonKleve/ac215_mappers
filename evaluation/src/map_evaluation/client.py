"""The backend's POST /api/v1/rag/search, over HTTP. Only the response fields evaluation reads.

/rag/search serves admin sessions only, so the client logs in as an admin first. An admin
session names one patient, but the search takes the patient from each request.
"""
import httpx
from pydantic import BaseModel, Field


class SearchedChunk(BaseModel):
    chunk_id: str
    patient_id: str
    dataset_id: str
    resource_id: str
    metadata: dict[str, object] = Field(default_factory=dict)


class SearchMetadata(BaseModel):
    dataset_id: str
    embedding_model_id: str


class SearchResponse(BaseModel):
    evidence: list[SearchedChunk]        # the top K, in rank order, before the context builder
    delivered_chunk_ids: list[str]       # the chunks the context builder keeps
    context_char_budget: int | None = None
    query_metadata: SearchMetadata


class SearchClient:
    def __init__(self, base_url: str, *, id_token: str | None = None,
                 transport: httpx.BaseTransport | None = None) -> None:
        # Cloud Run rejects unauthenticated calls; a local backend needs no token
        headers = {"Authorization": f"Bearer {id_token}"} if id_token else None
        self._http = httpx.Client(base_url=base_url, headers=headers, timeout=60.0, transport=transport)

    def login(self, patient_id: str) -> None:
        """Sign in as an admin (no password; the patient must exist in HAPI). The token lasts 8 hours."""
        response = self._http.post("/api/v1/auth/login", json={"role": "admin", "patient_id": patient_id})
        response.raise_for_status()
        self._http.headers["X-MAP-Session"] = response.json()["token"]

    def search(self, question: str, patient_id: str, k: int) -> SearchResponse:
        response = self._http.post("/api/v1/rag/search",
                                   json={"prompt": question, "patient_id": patient_id, "top_k": k})
        response.raise_for_status()
        return SearchResponse.model_validate(response.json())
