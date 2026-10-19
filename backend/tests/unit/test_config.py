import pytest

from domains.retrieval.errors import ConfigurationError
from application.rag_config import RAGSettings


def test_settings_use_v0_defaults() -> None:
    settings = RAGSettings.from_env({})

    assert settings.dataset_id == "coherent-synthea"
    assert settings.index_version == "v0"
    assert settings.embedding_model_id == "map-token-hash"
    assert settings.embedding_revision == "v1"
    assert settings.embedding_dimension == 128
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
        ("RAG_EMBEDDING_REVISION", "v2"),
        ("RAG_EMBEDDING_DIMENSION", "384"),
    ],
)
def test_settings_reject_unsupported_v0_embedding_configuration(
    name: str,
    value: str,
) -> None:
    with pytest.raises(ConfigurationError, match="embedding"):
        RAGSettings.from_env({name: value})
