import pytest

from domains.retrieval.errors import ConfigurationError
from application.rag_config import RAGSettings

# The values backend/.env.local-docker sets, with a placeholder database
VALID_ENV = {
    "DATABASE_URL": "postgresql://user:password@db:5432/ehr_db",
    "EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2",
    "MODEL_CACHE_DIR": "/models",
    "RAG_DATASET_ID": "synthea-boston-v2-demo",
    "RAG_INDEX_VERSION": "unrecorded",
    "RAG_EMBEDDING_REVISION": "unrecorded",
    "RAG_EMBEDDING_DIMENSION": "384",
    "RAG_TOP_K": "5",
    "RAG_MIN_SCORE": "0.0",
    "RAG_CONTEXT_CHAR_BUDGET": "6000",
}


def test_settings_read_every_value_from_the_environment() -> None:
    settings = RAGSettings.from_env(VALID_ENV)

    assert settings.database_url == "postgresql://user:password@db:5432/ehr_db"
    assert settings.dataset_id == "synthea-boston-v2-demo"
    assert settings.index_version == "unrecorded"
    assert settings.embedding_model_id == "sentence-transformers/all-MiniLM-L6-v2"
    assert settings.embedding_revision == "unrecorded"
    assert settings.embedding_dimension == 384
    assert settings.model_cache_dir == "/models"
    assert settings.top_k == 5
    assert settings.min_score == 0.0
    assert settings.context_char_budget == 6000


def test_settings_name_every_missing_variable() -> None:
    env = {name: value for name, value in VALID_ENV.items()
           if name not in ("DATABASE_URL", "RAG_TOP_K")}

    with pytest.raises(ConfigurationError, match="DATABASE_URL, RAG_TOP_K"):
        RAGSettings.from_env(env)


def test_settings_treat_a_blank_variable_as_missing() -> None:
    with pytest.raises(ConfigurationError, match="RAG_DATASET_ID"):
        RAGSettings.from_env({**VALID_ENV, "RAG_DATASET_ID": "  "})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RAG_TOP_K", "0"),
        ("RAG_TOP_K", "21"),
        ("RAG_TOP_K", "not-an-integer"),
        ("RAG_MIN_SCORE", "-1.1"),
        ("RAG_MIN_SCORE", "1.1"),
        ("RAG_MIN_SCORE", "nan"),
        ("RAG_CONTEXT_CHAR_BUDGET", "255"),
        ("RAG_CONTEXT_CHAR_BUDGET", "20001"),
    ],
)
def test_settings_reject_invalid_numeric_bounds(name: str, value: str) -> None:
    with pytest.raises(ConfigurationError):
        RAGSettings.from_env({**VALID_ENV, name: value})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RAG_EMBEDDING_MODEL_ID", "unsupported-model"),
        ("EMBEDDING_MODEL", "unsupported-model"),
        ("RAG_EMBEDDING_REVISION", "v2"),
        ("RAG_EMBEDDING_DIMENSION", "128"),
    ],
)
def test_settings_reject_unsupported_embedding_configuration(
    name: str,
    value: str,
) -> None:
    with pytest.raises(ConfigurationError, match="embedding"):
        RAGSettings.from_env({**VALID_ENV, name: value})
