from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RetrievalRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    prompt: str = Field(min_length=1, max_length=4000)
    patient_id: str = Field(min_length=1)
    top_k: int | None = Field(default=None, ge=1, le=20)

    @field_validator("prompt", "patient_id")
    @classmethod
    def strip_non_empty_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class IndexMetadata(BaseModel):
    model_config = ConfigDict(frozen=True)

    model_id: str
    revision: str
    dimension: int = Field(gt=0)
    normalization: str
    metric: str
    chunking_version: str
    dataset_id: str
    index_version: str

    def embedding_signature(self) -> tuple[str, str, int, str, str]:
        return (
            self.model_id,
            self.revision,
            self.dimension,
            self.normalization,
            self.metric,
        )


class EvidenceItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    evidence_id: str
    patient_id: str
    resource_type: str
    resource_id: str
    chunk_id: str
    text: str
    event_time: datetime | None = None
    source_reference: str
    source_uri: str | None = None
    similarity_score: float = Field(ge=-1.0, le=1.0)
    dataset_id: str
    index_version: str
    metadata: dict[str, object] = Field(default_factory=dict)


class QueryMetadata(BaseModel):
    model_config = ConfigDict(frozen=True)

    patient_id: str
    retrieval_count: int = Field(ge=0)
    dataset_id: str
    index_version: str
    embedding_model_id: str
    embedding_revision: str


class RetrievalResult(BaseModel):
    evidence: list[EvidenceItem]
    query_metadata: QueryMetadata
    warnings: list[str] = Field(default_factory=list)


class SearchResult(BaseModel):
    """evidence             the store's top K, in rank order, before the context builder ("found")
    delivered_chunk_ids  the chunks the context builder keeps, in order ("delivered")
    context_char_budget  the builder's character budget, so a measurement can record it
    """
    evidence: list[EvidenceItem]
    delivered_chunk_ids: list[str]
    context_char_budget: int | None = None
    query_metadata: QueryMetadata
    warnings: list[str] = Field(default_factory=list)


class RAGResponse(BaseModel):
    status: Literal["answered", "insufficient_evidence"]
    answer: str
    evidence: list[EvidenceItem]
    warnings: list[str] = Field(default_factory=list)
    query_metadata: QueryMetadata
