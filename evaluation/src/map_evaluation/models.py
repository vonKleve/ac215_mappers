from pydantic import BaseModel, ConfigDict, Field, model_validator


class RankedChunk(BaseModel):
    """One search result, in rank order. Only what scoring needs: which FHIR IDs the chunk holds."""
    model_config = ConfigDict(frozen=True)

    chunk_id: str
    source_ids: frozenset[str]


class RetrievalGold(BaseModel):
    """The correct answer to one question, for Tier 1.

    gold_ids     FHIR IDs of the records that answer the question (from a FHIR query, never from chunks)
    gold_chunks  every chunk of the patient that holds a gold ID -> the gold IDs it holds
                 (a history chunk holds many; empty if no chunk holds any, e.g. a chunker bug)
    """
    model_config = ConfigDict(frozen=True)

    gold_ids: frozenset[str] = Field(min_length=1)
    gold_chunks: dict[str, frozenset[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def chunks_hold_gold_ids_only(self) -> "RetrievalGold":
        for chunk_id, held in self.gold_chunks.items():
            if not held or not held <= self.gold_ids:
                raise ValueError(f"gold chunk {chunk_id!r} must hold a non-empty subset of the gold IDs")
        return self


class QuestionScores(BaseModel):
    """Tier 1 metrics for one question at one K."""
    model_config = ConfigDict(frozen=True)

    k: int
    recall: float
    precision: float
    mrr: float
    average_precision: float     # averaged over questions, this is MAP@K
    hit: float
    best_possible_recall: float
