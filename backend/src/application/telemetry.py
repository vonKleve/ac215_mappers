"""Sets up MAP's logs and traces: where they go, and in which format.

Logs: one JSON object per line on stdout, which `docker logs` shows locally and Cloud Run hands
to Cloud Logging. Every line carries the trace ID of its request, in the fields Cloud Logging
uses to link a log line to its trace.

Traces: OpenTelemetry. A setting, not the code, chooses where they go (OTEL_TRACES_EXPORTER):
  none       record trace IDs for the logs, export nothing (the default)
  otlp       to an OTLP endpoint, e.g. the local viewer in compose.observability.yaml
  gcp_trace  to Cloud Trace, in the project GOOGLE_CLOUD_PROJECT
OTEL_LOGS_EXPORTER=otlp also sends the logs to the OTLP endpoint (the local viewer's Loki).
"""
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

from opentelemetry import trace

from application.rag_config import RAGSettings
from application.settings import check_telemetry_env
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
    """Note which patient the current request is about: its span gets the pseudonym, and log
    lines of this request show the pseudonym wherever the raw ID would appear."""
    ref = patient_ref(patient_id)
    _current_patient.set((patient_id, ref))
    trace.get_current_span().set_attribute("map.patient_ref", ref)
    return ref


# ---------- logs ----------

class JsonFormatter(logging.Formatter):
    """One JSON object per log record, with the keys Cloud Logging reads: severity, message,
    time, and the trace and span of the request."""

    def __init__(self, project: str | None = None) -> None:
        super().__init__()
        self._project = project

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

        context = trace.get_current_span().get_span_context()
        if context.is_valid:
            trace_id, span_id = format(context.trace_id, "032x"), format(context.span_id, "016x")
            entry["trace_id"], entry["span_id"] = trace_id, span_id
            if self._project:
                entry["logging.googleapis.com/trace"] = f"projects/{self._project}/traces/{trace_id}"
                entry["logging.googleapis.com/spanId"] = span_id
                entry["logging.googleapis.com/trace_sampled"] = context.trace_flags.sampled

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
    handler.setFormatter(JsonFormatter(project=values.get("GOOGLE_CLOUD_PROJECT") or None))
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
    # OpenTelemetry's exporters log each batch. Keep only their warnings.
    for name in ("httpx", "httpcore", "opentelemetry"):
        logging.getLogger(name).setLevel(logging.WARNING)


# ---------- traces ----------

def configure_tracing(service_name: str, env: Mapping[str, str] | None = None) -> None:
    """Install the tracer provider and the exporters that OTEL_TRACES_EXPORTER and
    OTEL_LOGS_EXPORTER name. Export runs in the background, so a viewer that is down never
    slows or fails a request."""
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON

    values = os.environ if env is None else env
    check_telemetry_env(values)
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        # Every request is recorded (ALWAYS_ON), even when Cloud Run doesn't sample its own trace
        resource = Resource.create({"service.name": service_name, "service.version": app_version()})
        provider = TracerProvider(resource=resource, sampler=ALWAYS_ON)
        trace.set_tracer_provider(provider)
    # else: one exists already (tests install their own); add the exporters to it

    match values.get("OTEL_TRACES_EXPORTER", "none"):
        case "otlp":
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        case "gcp_trace":
            from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
            exporter = CloudTraceSpanExporter(project_id=values["GOOGLE_CLOUD_PROJECT"])
            provider.add_span_processor(BatchSpanProcessor(exporter))

    if values.get("OTEL_LOGS_EXPORTER", "none") == "otlp":
        from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
        from opentelemetry.sdk._logs import LoggerProvider
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        log_provider = LoggerProvider(resource=provider.resource)
        log_provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
        logging.getLogger().addHandler(otlp_log_handler(log_provider, values.get("GOOGLE_CLOUD_PROJECT") or None))


def otlp_log_handler(log_provider: object, project: str | None = None) -> logging.Handler:
    """A handler that sends log lines to an OTLP endpoint, with the same privacy rules as stdout.

    OpenTelemetry's LoggingHandler skips the formatter: it would send the raw message (with a raw
    patient ID) and the raw exception text (with URL credentials). So each record it gets is a
    copy whose body is the JSON line that stdout gets, and whose only extra attribute is `event`.
    """
    from opentelemetry.sdk._logs import LoggingHandler

    formatter = JsonFormatter(project=project)

    def private_copy(record: logging.LogRecord) -> logging.LogRecord:
        values = {key: value for key, value in vars(record).items()
                  if key in _RECORD_ATTRIBUTES and key != "color_message"}
        if event := getattr(record, "event", None):
            values["event"] = event
        values.update(msg=formatter.format(record), args=None, exc_info=None, exc_text=None, stack_info=None)
        return logging.makeLogRecord(values)

    handler = LoggingHandler(logger_provider=log_provider)
    handler.addFilter(private_copy)   # a filter that returns a record replaces it for this handler
    return handler


def shutdown_tracing() -> None:
    """Send the spans still waiting in the batch, e.g. when Cloud Run stops the container."""
    provider = trace.get_tracer_provider()
    if hasattr(provider, "force_flush"):
        provider.force_flush(timeout_millis=5000)


def current_trace_id() -> str | None:
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else None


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
        "traces_exporter": values.get("OTEL_TRACES_EXPORTER", "none"),
        "logs_exporter": values.get("OTEL_LOGS_EXPORTER", "none"),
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
