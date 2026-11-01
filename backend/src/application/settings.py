"""Runtime settings, read from environment variables.

The variables have no defaults, so a deploy that misses one stops at start-up instead of
connecting to the wrong place. Locally, compose.yaml loads them from backend/.env.local-docker
(and the Gemini key from ../secrets/secrets.env). Only DATA_DIR is optional: it is a path
inside the image, "data" everywhere.
"""
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from domains.retrieval.errors import ConfigurationError

# What the ingestion job reads
INGESTION_ENV = ("DATABASE_URL", "FHIR_SERVER_URL", "EMBEDDING_MODEL", "MODEL_CACHE_DIR")
# What the RAG engine reads (application/rag_config.py)
RAG_ENV = ("DATABASE_URL", "EMBEDDING_MODEL", "MODEL_CACHE_DIR", "RAG_DATASET_ID",
           "RAG_INDEX_VERSION", "RAG_EMBEDDING_REVISION", "RAG_EMBEDDING_DIMENSION",
           "RAG_TOP_K", "RAG_MIN_SCORE", "RAG_CONTEXT_CHAR_BUDGET")
# pydantic-ai takes the Gemini key under either name
GEMINI_KEY_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY")


def require_env(names: Iterable[str], env: Mapping[str, str] | None = None) -> None:
    """Raise one ConfigurationError that names every variable in `names` that is unset or blank."""
    values = os.environ if env is None else env
    missing = [name for name in names if not values.get(name, "").strip()]
    if missing:
        raise ConfigurationError(f"Missing environment variables: {', '.join(missing)}")


def check_api_env(env: Mapping[str, str] | None = None) -> None:
    """The API's start-up check: the RAG settings, HAPI's address (the agent reads it) and a Gemini key."""
    values = os.environ if env is None else env
    names = [*RAG_ENV, "FHIR_SERVER_URL"]
    if not any(values.get(name, "").strip() for name in GEMINI_KEY_ENV):
        names.append("GEMINI_API_KEY")   # neither name is set: report the one the README uses
    require_env(names, values)


@dataclass(frozen=True)
class Settings:
    database_url: str
    hapi_url: str
    embedding_model: str
    model_cache_dir: Path
    data_dir: Path = Path("data")


def get_settings() -> Settings:
    require_env(INGESTION_ENV)
    return Settings(
        database_url=os.environ["DATABASE_URL"],
        hapi_url=os.environ["FHIR_SERVER_URL"],
        embedding_model=os.environ["EMBEDDING_MODEL"],
        model_cache_dir=Path(os.environ["MODEL_CACHE_DIR"]),
        data_dir=Path(os.getenv("DATA_DIR") or "data"),
    )
