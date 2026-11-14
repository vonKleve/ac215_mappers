import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from adapters.embeddings.fastembed_embedder import MODELS as EMBEDDING_MODELS
from application.settings import RAG_ENV, require_env
from domains.retrieval.errors import ConfigurationError


@dataclass(frozen=True)
class RAGSettings:
    database_url: str
    dataset_id: str
    index_version: str
    embedding_model_id: str
    embedding_revision: str
    embedding_dimension: int
    top_k: int
    min_score: float
    context_char_budget: int
    model_cache_dir: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "RAGSettings":
        values = os.environ if env is None else env
        require_env(RAG_ENV, values)   # no defaults: a missing variable is an error
        # Query embeddings must live in the same vector space as the ingested chunks: a model MAP
        # supports, with that model's dimension
        shared_model = values["EMBEDDING_MODEL"]
        model_id = values.get("RAG_EMBEDDING_MODEL_ID", shared_model)
        revision = values["RAG_EMBEDDING_REVISION"]
        dimension = _integer(values, "RAG_EMBEDDING_DIMENSION")
        model = EMBEDDING_MODELS.get(model_id)
        if model is None or revision != "unrecorded" or dimension != model.dim:
            supported = ", ".join(f"{name} ({m.dim} dimensions)" for name, m in EMBEDDING_MODELS.items())
            raise ConfigurationError(f"The embedding configuration must be one of: {supported}.")
        if shared_model != model_id:
            raise ConfigurationError("The retrieval embedding model must match ingestion EMBEDDING_MODEL.")
        dataset_id = values["RAG_DATASET_ID"].strip()
        index_version = values["RAG_INDEX_VERSION"].strip()
        if index_version != "unrecorded":
            raise ConfigurationError("The ingestion index version must be unrecorded.")
        model_cache_dir = values["MODEL_CACHE_DIR"]
        legacy_cache = values.get("RAG_MODEL_CACHE_DIR")
        if legacy_cache and Path(legacy_cache) != Path(model_cache_dir):
            raise ConfigurationError("RAG_MODEL_CACHE_DIR conflicts with ingestion MODEL_CACHE_DIR.")

        top_k = _integer(values, "RAG_TOP_K")
        if not 1 <= top_k <= 20:
            raise ConfigurationError("RAG_TOP_K must be between 1 and 20.")

        min_score = _floating_point(values, "RAG_MIN_SCORE")
        if not math.isfinite(min_score) or not -1.0 <= min_score <= 1.0:
            raise ConfigurationError("RAG_MIN_SCORE must be between -1 and 1.")

        context_char_budget = _integer(values, "RAG_CONTEXT_CHAR_BUDGET")
        if not 256 <= context_char_budget <= 20000:
            raise ConfigurationError(
                "RAG_CONTEXT_CHAR_BUDGET must be between 256 and 20000."
            )

        return cls(
            database_url=values["DATABASE_URL"],
            dataset_id=dataset_id,
            index_version=index_version,
            embedding_model_id=model_id,
            embedding_revision=revision,
            embedding_dimension=dimension,
            top_k=top_k,
            min_score=min_score,
            context_char_budget=context_char_budget,
            model_cache_dir=model_cache_dir,
        )


def _integer(values: Mapping[str, str], name: str) -> int:
    try:
        return int(values[name])
    except ValueError as error:
        raise ConfigurationError(f"{name} must be an integer.") from error


def _floating_point(values: Mapping[str, str], name: str) -> float:
    try:
        return float(values[name])
    except ValueError as error:
        raise ConfigurationError(f"{name} must be numeric.") from error
