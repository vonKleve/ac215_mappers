import pytest

from domains.retrieval.errors import ConfigurationError
from application.rag_config import RAGSettings


def test_settings_use_ingestion_defaults() -> None:
    settings = RAGSettings.from_env({})

    assert settings.dataset_id == "synthea-boston-v2-demo"
    assert settings.index_version == "unrecorded"
    assert settings.embedding_model_id == "sentence-transformers/all-MiniLM-L6-v2"
    assert settings.embedding_revision == "unrecorded"
    assert settings.embedding_dimension == 384
    assert settings.model_cache_dir == "data/models"
    assert settings.top_k == 5
    assert settings.min_score == 0.0
    assert settings.context_char_budget == 6000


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
        RAGSettings.from_env({name: value})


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
        RAGSettings.from_env({name: value})
