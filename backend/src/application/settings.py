"""Runtime settings, read from environment variables.

Defaults suit running on your own machine against `docker compose` services
(localhost ports). compose.yaml sets the in-container values for app.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.getenv(name) or default


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: _env(
        "DATABASE_URL", "postgresql://postgres:mysecretpassword@localhost:5433/ehr_db"))
    hapi_url: str = field(default_factory=lambda: _env(
        "FHIR_SERVER_URL", "http://localhost:8080/fhir"))
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "data")))
    embedding_model: str = field(default_factory=lambda: _env(
        "EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"))
    model_cache_dir: Path = field(default_factory=lambda: Path(_env(
        "MODEL_CACHE_DIR", "data/models")))


def get_settings() -> Settings:
    return Settings()
