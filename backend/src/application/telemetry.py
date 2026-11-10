"""Sets up MAP's logs: one JSON object per line on stdout, which `docker logs` shows."""
import contextvars
import hashlib
import hmac
import json
import logging
import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from importlib import metadata
from urllib.parse import urlsplit

from application.rag_config import RAGSettings
from domains.observability import log_event, sanitize
from domains.retrieval.errors import ConfigurationError

# The standard LogRecord attributes; anything else on a record came from `extra`
# (uvicorn adds color_message: the same message with terminal colors)
_RECORD_ATTRIBUTES = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "color_message"}

MAX_STACK = 4000   # characters of a stack trace in one log line

_service_name = "map"
# The raw patient ID of the request being handled, so that log lines can replace it
_current_patient: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "map_current_patient", default=None)

logger = logging.getLogger("map.telemetry")


# ---------- the patient, pseudonymous ----------

def patient_ref(patient_id: str, secret: str | None = None) -> str:
    """A pseudonym for a patient: the same patient gets the same reference, but the reference
    does not reveal the ID. Keyed with the session secret, so nobody outside can compute it."""
    key = (secret or os.environ.get("SESSION_SECRET", "")).encode()
    return "p-" + hmac.new(key, b"map-patient-ref:" + patient_id.encode(), hashlib.sha256).hexdigest()[:16]


def bind_patient(patient_id: str) -> str:
    """Note which patient the current request is about: log lines of this request show the
    pseudonym wherever the raw ID would appear."""
    ref = patient_ref(patient_id)
    _current_patient.set((patient_id, ref))
    return ref


# ---------- logs ----------

class JsonFormatter(logging.Formatter):
    """One JSON object per log record: time, severity, message, and the event's fields."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "severity": record.levelname,
            "service": _service_name,
            "component": record.name,
            "message": record.getMessage(),
        }
        if event := getattr(record, "event", None):
            entry["event"] = event
        entry.update(getattr(record, "fields", None) or {})
        # Anything else passed in `extra` by libraries
        entry.update({key: value for key, value in vars(record).items()
                      if key not in _RECORD_ATTRIBUTES and key not in ("event", "fields")})
        if record.exc_info:
            entry["error_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            # The end of a stack says the most: the failing call and the error
            entry["stack"] = sanitize(self.formatException(record.exc_info), limit=None)[-MAX_STACK:]

        line = json.dumps(entry, default=str, ensure_ascii=False)
        if patient := _current_patient.get():
            line = line.replace(patient[0], patient[1])
        return line


def configure_logging(service_name: str, env: Mapping[str, str] | None = None) -> None:
    """JSON lines on stdout for every logger, uvicorn's included. Level from LOG_LEVEL (INFO)."""
    global _service_name
    values = os.environ if env is None else env
    _service_name = service_name
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(values.get("LOG_LEVEL", "INFO").upper())
    # uvicorn sets up its own handlers before it imports the app: send its lines through ours
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    # No access log: api/observability.py logs each request, without the health checks.
    # uvicorn writes access lines whenever this logger has a handler, its parents' included.
    access = logging.getLogger("uvicorn.access")
    access.handlers, access.propagate = [], False
    # httpx logs every request URL at INFO, and a FHIR search URL holds the patient ID.
    # Keep only its warnings.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


# ---------- start-up record ----------

def app_version() -> str:
    """APP_VERSION if the deploy sets it (e.g. a git commit), else the package version."""
    try:
        package = metadata.version("map-backend")
    except metadata.PackageNotFoundError:
        package = "unknown"
    return os.environ.get("APP_VERSION") or package


def _address(url: str | None) -> str | None:
    """host:port/path of a URL, without the user, the password or the query."""
    if not url:
        return None
    parts = urlsplit(url)
    return f"{parts.hostname}{f':{parts.port}' if parts.port else ''}{parts.path}"


def log_service_started(service_name: str, extra_config: Mapping[str, object] | None = None,
                        env: Mapping[str, str] | None = None) -> None:
    """One event with the configuration in use: what an answer depended on. No secrets."""
    values = os.environ if env is None else env
    config: dict[str, object] = {
        "app_version": app_version(),
        "database": _address(values.get("DATABASE_URL")),
        "fhir_server": _address(values.get("FHIR_SERVER_URL")),
        "embedding_model": values.get("EMBEDDING_MODEL"),
    }
    if values.get("RAG_DATASET_ID"):
        try:
            rag = RAGSettings.from_env(values)
        except ConfigurationError:
            pass   # the start-up check reports it; this record shows what it can
        else:
            config.update(dataset=rag.dataset_id, index_version=rag.index_version,
                          embedding_dimension=rag.embedding_dimension, top_k=rag.top_k,
                          min_score=rag.min_score, context_char_budget=rag.context_char_budget)
    config.update(extra_config or {})
    log_event(logger, logging.INFO, "service_started", f"{service_name} started", **config)
