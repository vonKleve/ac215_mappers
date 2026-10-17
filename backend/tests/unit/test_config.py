import pytest

from domains.retrieval.errors import ConfigurationError
from shared.config import RAGSettings


def test_settings_use_v0_defaults_with_required_demo_scope() -> None:
    settings = RAGSettings.from_env({"DEMO_ALLOWED_PATIENT_IDS": "patient-a"})

    assert settings.dataset_id == "coherent-synthea"
    assert settings.index_version == "v0"
    assert settings.embedding_model_id == "map-token-hash"
    assert settings.embedding_revision == "v1"
    assert settings.embedding_dimension == 128
    assert settings.top_k == 5
    assert settings.min_score == 0.0
    assert settings.context_char_budget == 6000
    assert settings.allowed_patient_ids == frozenset({"patient-a"})


def test_settings_parse_trim_and_deduplicate_demo_patient_ids() -> None:
    settings = RAGSettings.from_env(
        {"DEMO_ALLOWED_PATIENT_IDS": " patient-a,patient-b, patient-a "}
    )

    assert settings.allowed_patient_ids == frozenset({"patient-a", "patient-b"})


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
        RAGSettings.from_env(
            {
                "DEMO_ALLOWED_PATIENT_IDS": "patient-a",
                name: value,
            }
        )


@pytest.mark.parametrize("env", [{}, {"DEMO_ALLOWED_PATIENT_IDS": " ,  , "}])
def test_settings_fail_closed_without_demo_authorization_scope(
    env: dict[str, str],
) -> None:
    with pytest.raises(ConfigurationError, match="DEMO_ALLOWED_PATIENT_IDS"):
        RAGSettings.from_env(env)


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
        RAGSettings.from_env(
            {
                "DEMO_ALLOWED_PATIENT_IDS": "patient-a",
                name: value,
            }
        )
