import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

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
    backend: str = "token_hash"
    model_cache_dir: str | None = None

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

        backend = values.get("RAG_BACKEND", "token_hash")
        if backend not in {"token_hash", "ingestion"}:
            raise ConfigurationError("RAG_BACKEND must be token_hash or ingestion.")
        ingestion = backend == "ingestion"
        expected = (("sentence-transformers/all-MiniLM-L6-v2", "unrecorded", 384)
                    if ingestion else ("map-token-hash", "v1", 128))
        shared_model = values.get("EMBEDDING_MODEL") or expected[0]
        model_id = values.get("RAG_EMBEDDING_MODEL_ID", shared_model if ingestion else expected[0])
        revision = values.get("RAG_EMBEDDING_REVISION", expected[1])
        dimension = _integer(values, "RAG_EMBEDDING_DIMENSION", expected[2])
        if (model_id, revision, dimension) != expected:
            raise ConfigurationError(
                "The embedding configuration does not match the selected RAG backend."
            )
        if ingestion and shared_model != model_id:
            raise ConfigurationError("The retrieval embedding model must match ingestion EMBEDDING_MODEL.")
        dataset_id = values.get("RAG_DATASET_ID", "" if ingestion else "coherent-synthea").strip()
        index_version = values.get("RAG_INDEX_VERSION", "unrecorded" if ingestion else "v0").strip()
        if not dataset_id or not index_version:
            raise ConfigurationError("RAG_DATASET_ID and RAG_INDEX_VERSION must not be blank.")
        if ingestion and index_version != "unrecorded":
            raise ConfigurationError("The legacy ingestion index version must be unrecorded.")
        chunks_table = values.get("RAG_CHUNKS_TABLE", "chunks" if ingestion else "rag_chunks")
        metadata_table = values.get("RAG_INDEX_METADATA_TABLE", "chunk_datasets" if ingestion else "rag_index_metadata")
        if ingestion and (chunks_table, metadata_table) != ("chunks", "chunk_datasets"):
            raise ConfigurationError("Eric's ingestion store uses the chunks and chunk_datasets tables.")
        model_cache_dir = values.get("RAG_MODEL_CACHE_DIR") or None
        if ingestion:
            shared_cache = values.get("MODEL_CACHE_DIR") or None
            if model_cache_dir and shared_cache and Path(model_cache_dir) != Path(shared_cache):
                raise ConfigurationError("RAG_MODEL_CACHE_DIR conflicts with ingestion MODEL_CACHE_DIR.")
            model_cache_dir = shared_cache or model_cache_dir or "data/models"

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
            chunks_table=chunks_table,
            metadata_table=metadata_table,
            dataset_id=dataset_id,
            index_version=index_version,
            embedding_model_id=model_id,
            embedding_revision=revision,
            embedding_dimension=dimension,
            top_k=top_k,
            min_score=min_score,
            context_char_budget=context_char_budget,
            demo_subject_id=values.get("DEMO_SUBJECT_ID", "local-demo-user"),
            allowed_patient_ids=allowed_patient_ids,
            backend=backend,
            model_cache_dir=model_cache_dir,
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
