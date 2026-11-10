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
# The key that signs session tokens (application/sessions.py). RFC 7518 section 3.2 requires
# an HS256 key of at least 256 bits, so at least 32 characters.
SESSION_SECRET_MIN_LENGTH = 32
# Where traces and logs may go (application/telemetry.py); "none" when the variable is unset
TRACES_EXPORTERS = ("none", "otlp", "gcp_trace")
LOGS_EXPORTERS = ("none", "otlp")


def require_env(names: Iterable[str], env: Mapping[str, str] | None = None) -> None:
    """Raise one ConfigurationError that names every variable in `names` that is unset or blank."""
    values = os.environ if env is None else env
    missing = [name for name in names if not values.get(name, "").strip()]
    if missing:
        raise ConfigurationError(f"Missing environment variables: {', '.join(missing)}")


def check_telemetry_env(env: Mapping[str, str] | None = None) -> None:
    """Fail at start-up on an exporter name that would otherwise be ignored."""
    values = os.environ if env is None else env
    traces = values.get("OTEL_TRACES_EXPORTER", "none")
    if traces not in TRACES_EXPORTERS:
        raise ConfigurationError(f"OTEL_TRACES_EXPORTER must be one of {', '.join(TRACES_EXPORTERS)}.")
    if traces == "gcp_trace" and not values.get("GOOGLE_CLOUD_PROJECT"):
        raise ConfigurationError("OTEL_TRACES_EXPORTER=gcp_trace needs GOOGLE_CLOUD_PROJECT.")
    if values.get("OTEL_LOGS_EXPORTER", "none") not in LOGS_EXPORTERS:
        raise ConfigurationError(f"OTEL_LOGS_EXPORTER must be one of {', '.join(LOGS_EXPORTERS)}.")
    if "otlp" in (traces, values.get("OTEL_LOGS_EXPORTER")) and not values.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        raise ConfigurationError("The otlp exporter needs OTEL_EXPORTER_OTLP_ENDPOINT.")


def check_api_env(env: Mapping[str, str] | None = None) -> None:
    """The API's start-up check: the RAG settings, HAPI's address (the agent reads it), a Gemini
    key and the key that signs session tokens."""
    values = os.environ if env is None else env
    names = [*RAG_ENV, "FHIR_SERVER_URL", "SESSION_SECRET"]
    if not any(values.get(name, "").strip() for name in GEMINI_KEY_ENV):
        names.append("GEMINI_API_KEY")   # neither name is set: report the one the README uses
    require_env(names, values)
    check_telemetry_env(values)
    if len(values["SESSION_SECRET"]) < SESSION_SECRET_MIN_LENGTH:
        # A short HS256 key can be brute-forced offline from any token, so anyone could sign in as anyone
        raise ConfigurationError(
            f"SESSION_SECRET must be at least {SESSION_SECRET_MIN_LENGTH} characters "
            "(RFC 7518 section 3.2: an HS256 key has at least 256 bits)."
        )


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
