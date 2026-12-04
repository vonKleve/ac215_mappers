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
# The agent's model (agent/map_agent.py) is "<provider>:<model>", as pydantic-ai names models.
# "google:<model>" calls the Gemini API with a key
# (Compose), "google-cloud:<model>" calls Vertex AI as the service account (Cloud Run)
GOOGLE_PROVIDERS = ("google", "google-cloud")
# The key that signs session tokens (application/sessions.py). RFC 7518 section 3.2 requires
# an HS256 key of at least 256 bits, so at least 32 characters.
SESSION_SECRET_MIN_LENGTH = 32
# The length range of a password that is the only factor: NIST SP 800-63B-4 section 3.1.1.2 sets
# the minimum at 15 and requires accepting at least 64 characters. Here to keep argon2 out of the
# ingestion image, which imports this module; application/passwords.py imports them.
PASSWORD_MIN_LENGTH = 15
PASSWORD_MAX_LENGTH = 128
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


def language_model_env(values: Mapping[str, str]) -> list[str]:
    """What a Google model needs: on Vertex AI the project and location, on the Gemini API a key.
    Other providers check their own variables (check_language_model)."""
    provider = values.get("LANGUAGE_MODEL", "").partition(":")[0]
    if provider == "google-cloud":
        return ["GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION"]
    if provider == "google" and not any(values.get(name, "").strip() for name in GEMINI_KEY_ENV):
        return ["GEMINI_API_KEY"]   # neither name is set: report the one the README uses
    return []


def check_language_model(values: Mapping[str, str]) -> None:
    """Check LANGUAGE_MODEL: "<provider>:<model>" with a provider pydantic-ai knows.

    For a provider other than Google's, this builds the provider once, so a variable it needs
    (for example VLLM_BASE_URL) is missed at start-up, not at the first question. Building it makes
    no network call, but it reads os.environ, not `values`."""
    # Imported here: only app has pydantic-ai (the "api" group), and the ingestion job imports
    # this module too
    from pydantic_ai.exceptions import UserError
    from pydantic_ai.providers import infer_provider, infer_provider_class

    if values["LANGUAGE_MODEL"] == "test":
        return   # the stub of agent/stub_model.py: no provider, no key, for system tests only
    provider, _, model_name = values["LANGUAGE_MODEL"].partition(":")
    if not model_name.strip():
        raise ConfigurationError("LANGUAGE_MODEL must be <provider>:<model>, as pydantic-ai names "
                                 "models, for example google-cloud:gemini-3.1-flash-lite.")
    try:
        infer_provider_class(provider)
    except ValueError:
        raise ConfigurationError(f"LANGUAGE_MODEL names a provider that pydantic-ai doesn't know: "
                                 f"{provider}.") from None
    except ImportError as error:   # the provider's SDK isn't installed
        raise ConfigurationError(f"LANGUAGE_MODEL={values['LANGUAGE_MODEL']}: {error}") from None
    if provider == "google-cloud" and any(values.get(name, "").strip() for name in GEMINI_KEY_ENV):
        # pydantic-ai would send the key to Vertex AI (Express Mode) instead of using the service account
        raise ConfigurationError("LANGUAGE_MODEL=google-cloud:... calls Vertex AI as the service account: "
                                 "unset GEMINI_API_KEY and GOOGLE_API_KEY.")
    if provider not in GOOGLE_PROVIDERS:
        try:
            infer_provider(provider)
        except UserError as error:
            raise ConfigurationError(f"LANGUAGE_MODEL={values['LANGUAGE_MODEL']}: {error}") from None


def check_feature_flags_env(values: Mapping[str, str]) -> None:
    """DAILY_QUESTION_LIMIT is the default of a feature flag (application/feature_flags.py);
    FEATURE_FLAGS, if set, is a gs:// object or a local path."""
    limit = values["DAILY_QUESTION_LIMIT"].strip()
    if not (limit.isascii() and limit.isdigit()):
        raise ConfigurationError("DAILY_QUESTION_LIMIT must be an integer of 0 or more.")
    location = values.get("FEATURE_FLAGS", "").strip()
    if location.startswith("gs://"):
        bucket, _, name = location.removeprefix("gs://").partition("/")
        if not bucket or not name:
            raise ConfigurationError("FEATURE_FLAGS must be gs://<bucket>/<object> or a local file path.")


def check_api_env(env: Mapping[str, str] | None = None) -> None:
    """The API's start-up check: the RAG settings, HAPI's address (the agent reads it), the
    language model and what it needs, the key that signs session tokens, and the daily question
    limit, and the admin's and the demo patients' passwords."""
    values = os.environ if env is None else env
    names = [*RAG_ENV, "FHIR_SERVER_URL", "SESSION_SECRET", "LANGUAGE_MODEL", "DAILY_QUESTION_LIMIT",
             "ADMIN_PASSWORD", "DEMO_PATIENT_PASSWORD", *language_model_env(values)]
    try:
        require_env(names, values)
    except ConfigurationError as error:
        if "GEMINI_API_KEY" not in str(error):
            raise
        # The one setting a new checkout lacks: say where it goes
        raise ConfigurationError(
            f"{error}. Locally, put GEMINI_API_KEY=<your key> in ../secrets/secrets.env, next to the repo "
            "(docs/runbooks/local.md), or run the stub model without a key: "
            "docker compose -f compose.yaml -f compose.ci.yaml up -d"
        ) from None
    check_feature_flags_env(values)
    check_language_model(values)
    check_telemetry_env(values)
    if len(values["SESSION_SECRET"]) < SESSION_SECRET_MIN_LENGTH:
        # A short HS256 key can be brute-forced offline from any token, so anyone could sign in as anyone
        raise ConfigurationError(
            f"SESSION_SECRET must be at least {SESSION_SECRET_MIN_LENGTH} characters "
            "(RFC 7518 section 3.2: an HS256 key has at least 256 bits)."
        )
    for name in ("ADMIN_PASSWORD", "DEMO_PATIENT_PASSWORD"):
        # Only the name goes in the message, never the value
        if not PASSWORD_MIN_LENGTH <= len(values[name]) <= PASSWORD_MAX_LENGTH:
            raise ConfigurationError(
                f"{name} must be {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters.")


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
