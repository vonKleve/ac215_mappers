from pathlib import Path

import pytest

from application.settings import (INGESTION_ENV, PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH, RAG_ENV, SESSION_SECRET_MIN_LENGTH, check_api_env,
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
    "FHIR_SERVER_URL": "set", "SESSION_SECRET": "x" * SESSION_SECRET_MIN_LENGTH,
    "LANGUAGE_MODEL": "google:gemini-3.1-flash-lite", "DAILY_QUESTION_LIMIT": "1000",
    "ADMIN_PASSWORD": "a" * PASSWORD_MIN_LENGTH, "DEMO_PATIENT_PASSWORD": "d" * PASSWORD_MAX_LENGTH}
# The same model on Vertex AI, as Cloud Run calls it: a project and a location instead of a key
VERTEX_VALUES = API_VALUES | {"LANGUAGE_MODEL": "google-cloud:gemini-3.1-flash-lite",
                              "GOOGLE_CLOUD_PROJECT": "ac215-map", "GOOGLE_CLOUD_LOCATION": "global"}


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


def test_api_check_reports_hapi_the_session_key_and_the_model() -> None:
    env = {name: "set" for name in RAG_ENV}

    with pytest.raises(ConfigurationError, match="FHIR_SERVER_URL, SESSION_SECRET, LANGUAGE_MODEL, DAILY_QUESTION_LIMIT, ADMIN_PASSWORD, DEMO_PATIENT_PASSWORD$"):
        check_api_env(env)


def test_api_check_reports_the_gemini_key() -> None:
    with pytest.raises(ConfigurationError, match="Missing environment variables: GEMINI_API_KEY"):
        check_api_env(API_VALUES)


def test_a_missing_gemini_key_says_where_to_put_it() -> None:
    with pytest.raises(ConfigurationError, match=r"\.\./secrets/secrets\.env.*compose\.ci\.yaml"):
        check_api_env(API_VALUES)


@pytest.mark.parametrize("key_name", ["GEMINI_API_KEY", "GOOGLE_API_KEY"])
def test_api_check_accepts_either_gemini_key_name(key_name: str) -> None:
    env = API_VALUES | {key_name: "key"}

    check_api_env(env)


def test_api_check_refuses_a_short_session_secret() -> None:
    env = API_VALUES | {"GEMINI_API_KEY": "key", "SESSION_SECRET": "x" * (SESSION_SECRET_MIN_LENGTH - 1)}

    with pytest.raises(ConfigurationError, match="SESSION_SECRET must be at least 32 characters"):
        check_api_env(env)


@pytest.mark.parametrize("name", ["ADMIN_PASSWORD", "DEMO_PATIENT_PASSWORD"])
@pytest.mark.parametrize("value", ["p" * (PASSWORD_MIN_LENGTH - 1), "p" * (PASSWORD_MAX_LENGTH + 1)])
def test_api_check_refuses_a_password_out_of_range_without_showing_it(name: str, value: str) -> None:
    env = API_VALUES | {"GEMINI_API_KEY": "key", name: value}

    with pytest.raises(ConfigurationError, match=f"{name} must be 15 to 128 characters") as refused:
        check_api_env(env)

    assert value not in str(refused.value)


@pytest.mark.parametrize("name", ["ADMIN_PASSWORD", "DEMO_PATIENT_PASSWORD"])
def test_api_check_reports_a_missing_password(name: str) -> None:
    env = {key: value for key, value in API_VALUES.items() if key != name} | {"GEMINI_API_KEY": "key"}

    with pytest.raises(ConfigurationError, match=f"Missing environment variables: {name}"):
        check_api_env(env)


def test_api_check_accepts_vertex_ai_without_a_key() -> None:
    check_api_env(VERTEX_VALUES)


def test_api_check_reports_what_vertex_ai_needs() -> None:
    env = {name: value for name, value in VERTEX_VALUES.items() if not name.startswith("GOOGLE_CLOUD_")}

    with pytest.raises(ConfigurationError, match="GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION"):
        check_api_env(env)


@pytest.mark.parametrize("key_name", ["GEMINI_API_KEY", "GOOGLE_API_KEY"])
def test_api_check_refuses_a_key_with_vertex_ai(key_name: str) -> None:
    # pydantic-ai would send the key to Vertex AI instead of using the service account
    with pytest.raises(ConfigurationError, match="unset GEMINI_API_KEY and GOOGLE_API_KEY"):
        check_api_env(VERTEX_VALUES | {key_name: "key"})


@pytest.mark.parametrize("model", ["gemini-3.1-flash-lite", "google:", "google-cloud: ", "vllm:"])
def test_api_check_refuses_a_model_without_provider_or_name(model: str) -> None:
    # Every other variable is set, so only the model name is wrong
    with pytest.raises(ConfigurationError, match="LANGUAGE_MODEL must be <provider>:<model>"):
        check_api_env(VERTEX_VALUES | {"GEMINI_API_KEY": "key", "LANGUAGE_MODEL": model})


def test_api_check_refuses_an_unknown_provider() -> None:
    with pytest.raises(ConfigurationError, match="provider that pydantic-ai doesn't know: nonsense"):
        check_api_env(API_VALUES | {"LANGUAGE_MODEL": "nonsense:some-model"})


# Other providers read their own variables from the environment, such as a self-hosted model
# behind vLLM or an OpenAI-compatible server; none of them needs a Gemini key
OTHER_PROVIDERS = [("vllm:qwen3-8b", "VLLM_BASE_URL", "http://vllm:8000/v1"),
                   ("openai:gpt-5", "OPENAI_API_KEY", "key")]


@pytest.mark.parametrize(("model", "variable", "value"), OTHER_PROVIDERS)
def test_api_check_accepts_another_provider(monkeypatch: pytest.MonkeyPatch, model: str,
                                            variable: str, value: str) -> None:
    monkeypatch.setenv(variable, value)

    check_api_env(API_VALUES | {"LANGUAGE_MODEL": model})


@pytest.mark.parametrize(("model", "variable", "value"), OTHER_PROVIDERS)
def test_api_check_reports_what_another_provider_needs(monkeypatch: pytest.MonkeyPatch, model: str,
                                                       variable: str, value: str) -> None:
    for name in ("VLLM_BASE_URL", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ConfigurationError, match=variable):
        check_api_env(API_VALUES | {"LANGUAGE_MODEL": model})


def test_api_check_needs_the_daily_question_limit() -> None:
    env = {name: value for name, value in VERTEX_VALUES.items() if name != "DAILY_QUESTION_LIMIT"}

    with pytest.raises(ConfigurationError, match="Missing environment variables: DAILY_QUESTION_LIMIT"):
        check_api_env(env)


@pytest.mark.parametrize("value", ["many", "-1", "1.5", "1e3"])
def test_api_check_refuses_a_bad_daily_question_limit(value: str) -> None:
    with pytest.raises(ConfigurationError, match="DAILY_QUESTION_LIMIT must be an integer of 0 or more"):
        check_api_env(VERTEX_VALUES | {"DAILY_QUESTION_LIMIT": value})


def test_api_check_accepts_a_zero_limit_and_the_flag_file_locations() -> None:
    for location in ("", "/app/data/flags.json", "gs://bucket/flags.json"):
        check_api_env(VERTEX_VALUES | {"DAILY_QUESTION_LIMIT": "0", "FEATURE_FLAGS": location})


@pytest.mark.parametrize("location", ["gs://", "gs://bucket", "gs://bucket/", "gs:///flags.json"])
def test_api_check_refuses_a_flag_file_without_bucket_or_object(location: str) -> None:
    with pytest.raises(ConfigurationError, match="FEATURE_FLAGS must be gs://<bucket>/<object>"):
        check_api_env(VERTEX_VALUES | {"FEATURE_FLAGS": location})


def test_api_check_accepts_the_test_stub_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    check_api_env(API_VALUES | {"LANGUAGE_MODEL": "test"})


def test_api_check_names_the_missing_gemini_key_for_the_default_model() -> None:
    values = {name: value for name, value in API_VALUES.items() if name not in ("GEMINI_API_KEY", "GOOGLE_API_KEY")}

    with pytest.raises(ConfigurationError, match="Missing environment variables: GEMINI_API_KEY"):
        check_api_env(values)
