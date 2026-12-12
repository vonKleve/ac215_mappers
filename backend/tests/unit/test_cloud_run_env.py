"""infra/env/*.yaml must pass the same start-up checks as the containers on Cloud Run.

A missing or invalid setting there stops app or the ingestion job on Cloud Run, so these
tests catch it before `pulumi up`.
"""
from pathlib import Path

import yaml

from application.rag_config import RAGSettings
from application.settings import INGESTION_ENV, check_api_env, require_env

ENV_DIR = Path(__file__).resolve().parents[3] / "infra" / "env"

# What infra/src/cloud_run.py adds to the files: HAPI's URL, the project, the dataset (from
# infra/env/datasets.yaml), and the secrets from Secret Manager (DATABASE_URL here; SESSION_SECRET
# and the two passwords in each test)
ADDED_BY_CLOUD_RUN = {
    "FHIR_SERVER_URL": "http://10.10.0.2:8080/fhir",
    "GOOGLE_CLOUD_PROJECT": "ac215-map",
    "RAG_DATASET_ID": "synthea-boston-v2-demo",
    "DATABASE_URL": "postgresql://ehr_app:password@10.20.0.3:5432/ehr_db",
}


def load(name: str) -> dict[str, str]:
    values = yaml.safe_load((ENV_DIR / f"{name}.yaml").read_text())
    assert all(isinstance(value, str) for value in values.values()), "Cloud Run needs quoted values"
    return values


def test_app_settings_pass_the_start_up_check() -> None:
    # The infra stack generates a 64-character session secret and, unless set, 24-character passwords. There is no Gemini key: the app
    # calls Gemini on Vertex AI as its service account
    env = {**load("app"), **ADDED_BY_CLOUD_RUN, "SESSION_SECRET": "s" * 64,
           "ADMIN_PASSWORD": "a" * 24, "DEMO_PATIENT_PASSWORD": "d" * 24}
    check_api_env(env)
    RAGSettings.from_env(env)


def test_app_calls_gemini_on_vertex_ai() -> None:
    assert load("app")["LANGUAGE_MODEL"].startswith("google-cloud:")


def test_ingestion_settings_pass_the_start_up_check() -> None:
    require_env(INGESTION_ENV, {**load("ingestion"), **ADDED_BY_CLOUD_RUN})


def test_app_and_ingestion_use_the_model_in_the_image() -> None:
    app, ingestion = load("app"), load("ingestion")
    assert app["EMBEDDING_MODEL"] == ingestion["EMBEDDING_MODEL"]
    # backend/Dockerfile copies the model to /models
    assert app["MODEL_CACHE_DIR"] == ingestion["MODEL_CACHE_DIR"] == "/models"
