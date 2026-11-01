from pathlib import Path

import pytest

from application.settings import INGESTION_ENV, RAG_ENV, check_api_env, get_settings
from domains.retrieval.errors import ConfigurationError

INGESTION_VALUES = {
    "DATABASE_URL": "postgresql://user:password@db:5432/ehr_db",
    "FHIR_SERVER_URL": "http://hapi:8080/fhir",
    "EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2",
    "MODEL_CACHE_DIR": "/models",
}


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in {*INGESTION_ENV, *RAG_ENV, "DATA_DIR", "GEMINI_API_KEY", "GOOGLE_API_KEY"}:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_ingestion_settings_come_from_the_environment(clean_env: pytest.MonkeyPatch) -> None:
    for name, value in INGESTION_VALUES.items():
        clean_env.setenv(name, value)

    settings = get_settings()

    assert settings.database_url == "postgresql://user:password@db:5432/ehr_db"
    assert settings.hapi_url == "http://hapi:8080/fhir"
    assert settings.model_cache_dir == Path("/models")
    assert settings.data_dir == Path("data")   # the only optional variable


def test_ingestion_settings_name_every_missing_variable(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("EMBEDDING_MODEL", INGESTION_VALUES["EMBEDDING_MODEL"])

    with pytest.raises(ConfigurationError,
                       match="DATABASE_URL, FHIR_SERVER_URL, MODEL_CACHE_DIR"):
        get_settings()


def test_api_check_reports_hapi_and_the_gemini_key() -> None:
    env = {name: "set" for name in RAG_ENV}

    with pytest.raises(ConfigurationError, match="FHIR_SERVER_URL, GEMINI_API_KEY"):
        check_api_env(env)


@pytest.mark.parametrize("key_name", ["GEMINI_API_KEY", "GOOGLE_API_KEY"])
def test_api_check_accepts_either_gemini_key_name(key_name: str) -> None:
    env = {name: "set" for name in RAG_ENV} | {"FHIR_SERVER_URL": "set", key_name: "key"}

    check_api_env(env)
