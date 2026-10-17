import math
import os
from collections.abc import Mapping
from dataclasses import dataclass

from domains.retrieval.errors import ConfigurationError


@dataclass(frozen=True)
class RAGSettings:
    database_url: str
    chunks_table: str
    metadata_table: str
    dataset_id: str
    index_version: str
    embedding_model_id: str
    embedding_revision: str
    embedding_dimension: int
    top_k: int
    min_score: float
    context_char_budget: int
    demo_subject_id: str
    allowed_patient_ids: frozenset[str]

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "RAGSettings":
        values = os.environ if env is None else env
        allowed_patient_ids = frozenset(
            item.strip()
            for item in values.get("DEMO_ALLOWED_PATIENT_IDS", "").split(",")
            if item.strip()
        )
        if not allowed_patient_ids:
            raise ConfigurationError(
                "DEMO_ALLOWED_PATIENT_IDS must define at least one synthetic patient."
            )

        model_id = values.get("RAG_EMBEDDING_MODEL_ID", "map-token-hash")
        revision = values.get("RAG_EMBEDDING_REVISION", "v1")
        dimension = _integer(values, "RAG_EMBEDDING_DIMENSION", 128)
        if (model_id, revision, dimension) != ("map-token-hash", "v1", 128):
            raise ConfigurationError(
                "The v0 embedding configuration must use map-token-hash v1 with dimension 128."
            )

        top_k = _integer(values, "RAG_TOP_K", 5)
        if not 1 <= top_k <= 20:
            raise ConfigurationError("RAG_TOP_K must be between 1 and 20.")

        min_score = _floating_point(values, "RAG_MIN_SCORE", 0.0)
        if not math.isfinite(min_score) or not -1.0 <= min_score <= 1.0:
            raise ConfigurationError("RAG_MIN_SCORE must be between -1 and 1.")

        context_char_budget = _integer(values, "RAG_CONTEXT_CHAR_BUDGET", 6000)
        if not 256 <= context_char_budget <= 20000:
            raise ConfigurationError(
                "RAG_CONTEXT_CHAR_BUDGET must be between 256 and 20000."
            )

        return cls(
            database_url=values.get(
                "DATABASE_URL",
                "postgresql://postgres:mysecretpassword@localhost:5433/ehr_db",
            ),
            chunks_table=values.get("RAG_CHUNKS_TABLE", "rag_chunks"),
            metadata_table=values.get("RAG_INDEX_METADATA_TABLE", "rag_index_metadata"),
            dataset_id=values.get("RAG_DATASET_ID", "coherent-synthea"),
            index_version=values.get("RAG_INDEX_VERSION", "v0"),
            embedding_model_id=model_id,
            embedding_revision=revision,
            embedding_dimension=dimension,
            top_k=top_k,
            min_score=min_score,
            context_char_budget=context_char_budget,
            demo_subject_id=values.get("DEMO_SUBJECT_ID", "local-demo-user"),
            allowed_patient_ids=allowed_patient_ids,
        )


def _integer(values: Mapping[str, str], name: str, default: int) -> int:
    try:
        return int(values.get(name, str(default)))
    except ValueError as error:
        raise ConfigurationError(f"{name} must be an integer.") from error


def _floating_point(values: Mapping[str, str], name: str, default: float) -> float:
    try:
        return float(values.get(name, str(default)))
    except ValueError as error:
        raise ConfigurationError(f"{name} must be numeric.") from error
