from typing import Literal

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


class EvalQuestion(BaseModel):
    """One Tier 1 question, as read from the question file (provisional shape until the EV-1 format is agreed).

    question_type  latest_value, trend, current_medicines, current_conditions or event
    split          dev patients are for tuning; test patients are run once, at the end
    """
    model_config = ConfigDict(frozen=True)

    qid: str
    question: str = Field(min_length=1)
    question_type: str
    patient_id: str
    split: Literal["dev", "test"]
    gold: RetrievalGold


class QuestionResult(BaseModel):
    """Scores for one question, at the search ("found") and after the context builder ("delivered")."""
    model_config = ConfigDict(frozen=True)

    qid: str
    question_type: str
    split: Literal["dev", "test"]
    found: QuestionScores
    delivered: QuestionScores
    found_chunk_ids: list[str]
    delivered_chunk_ids: list[str]
    out_of_scope_chunks: int     # other patient or other dataset; must be 0
    search_seconds: float
