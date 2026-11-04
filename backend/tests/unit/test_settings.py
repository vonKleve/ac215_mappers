from pathlib import Path

import pytest

from application.settings import (INGESTION_ENV, RAG_ENV, SESSION_SECRET_MIN_LENGTH, check_api_env,
                                  get_settings)
from domains.retrieval.errors import ConfigurationError

INGESTION_VALUES = {
    "DATABASE_URL": "postgresql://user:password@db:5432/ehr_db",
    "FHIR_SERVER_URL": "http://hapi:8080/fhir",
    "EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2",
    "MODEL_CACHE_DIR": "/models",
}
# What the API's start-up check needs, except the Gemini key
API_VALUES = {name: "set" for name in RAG_ENV} | {
    "FHIR_SERVER_URL": "set", "SESSION_SECRET": "x" * SESSION_SECRET_MIN_LENGTH}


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


def test_api_check_reports_hapi_the_session_key_and_the_gemini_key() -> None:
    env = {name: "set" for name in RAG_ENV}

    with pytest.raises(ConfigurationError, match="FHIR_SERVER_URL, SESSION_SECRET, GEMINI_API_KEY"):
        check_api_env(env)


@pytest.mark.parametrize("key_name", ["GEMINI_API_KEY", "GOOGLE_API_KEY"])
def test_api_check_accepts_either_gemini_key_name(key_name: str) -> None:
    env = API_VALUES | {key_name: "key"}

    check_api_env(env)


def test_api_check_refuses_a_short_session_secret() -> None:
    env = API_VALUES | {"GEMINI_API_KEY": "key", "SESSION_SECRET": "x" * (SESSION_SECRET_MIN_LENGTH - 1)}

    with pytest.raises(ConfigurationError, match="SESSION_SECRET must be at least 32 characters"):
        check_api_env(env)
