"""What MAP records about its own work: the error classes, events, and how a failure is recorded.

Every layer uses this module, so it lives at the bottom. It needs only the logging module and
the OpenTelemetry API, and both do nothing until application/telemetry.py configures them.

Privacy: no signal may carry question text, answer text, record content, patient names or
secrets. So events take counts, durations and classes, and failure details pass sanitize().
"""
import logging
import re
from enum import StrEnum
from typing import Literal

from opentelemetry import trace
from opentelemetry.trace import Span, StatusCode


class ErrorClass(StrEnum):
    """Each failure gets exactly one class. Users see the class, never the technical details."""

    MODEL_QUOTA = "model_quota"                    # the language model refuses: quota or rate limit
    MODEL_ERROR = "model_error"                    # the language model fails or sends a bad response
    STEP_LIMIT = "step_limit"                      # the agent reached its limit of model requests
    DATABASE_ERROR = "database_error"              # the database fails while answering a query
    POSTGRES_UNAVAILABLE = "postgres_unavailable"  # no connection to the database
    HAPI_UNAVAILABLE = "hapi_unavailable"          # HAPI does not answer: timeout, no connection, 5xx
    HAPI_REJECTED = "hapi_rejected"                # HAPI rejects the request: 4xx, e.g. a bad parameter
    PATIENT_NOT_FOUND = "patient_not_found"        # no patient with this ID
    UPLOAD_REJECTED = "upload_rejected"            # an uploaded file MAP can't load: format, size, patient
    FEATURE_PAUSED = "feature_paused"              # an operator switched the feature off (feature flags)
    DAILY_LIMIT = "daily_limit"                    # today's question limit is reached
    LOGIN_FAILED = "login_failed"                  # wrong patient ID or password at login
    INTERNAL = "internal"                          # any other failure


class ClassifiedError(Exception):
    """An error that knows its class. Subclasses set error_class."""

    error_class: ErrorClass = ErrorClass.INTERNAL


# Failures caused by what the caller sent, not by the system: logged as warnings
_CALLER_MISTAKES = frozenset({ErrorClass.PATIENT_NOT_FOUND, ErrorClass.UPLOAD_REJECTED})
# Deliberate states, not failures: an operator paused a feature, a limit was reached, or a login was refused. Also warnings.
_DELIBERATE_REFUSALS = frozenset({ErrorClass.FEATURE_PAUSED, ErrorClass.DAILY_LIMIT, ErrorClass.LOGIN_FAILED})

# Where a failure happened. A request failure ends the request. A tool failure goes back to
# the model and the agent continues, so the user may still get an answer.
FailureLevel = Literal["request", "tool"]

_URL_CREDENTIALS = re.compile(r"(\w+://)[^/@\s]+@")      # postgresql://user:password@host
_URL_QUERY = re.compile(r"(\w+://[^\s?]+)\?[^\s'\"]*")    # ...?patient=<id>&code=...
MAX_DETAILS = 500


def sanitize(text: str, limit: int | None = MAX_DETAILS) -> str:
    """Technical details without URL credentials or query strings (they can hold a patient ID),
    cut to `limit` characters."""
    text = _URL_QUERY.sub(r"\1?…", _URL_CREDENTIALS.sub(r"\1***@", text))
    return text if limit is None else text[:limit]


def log_event(logger: logging.Logger, level: int, event: str, message: str, *,
              exc_info: BaseException | None = None, **fields: object) -> None:
    """One structured event: the JSON log line gets `event` and every field as its own key."""
    logger.log(level, message, exc_info=exc_info, extra={"event": event, "fields": fields})


def record_failure(error_class: ErrorClass, *, level: FailureLevel, component: str,
                   error: BaseException | None = None, details: str | None = None,
                   span: Span | None = None) -> None:
    """Record one failure: an error event in the log, and the class on the span (the current
    one by default), which is marked as failed."""
    span = span or trace.get_current_span()
    span.set_status(StatusCode.ERROR, error_class.value)
    span.set_attribute("map.error_class", error_class.value)
    span.set_attribute("map.error_level", level)

    fields: dict[str, object] = {"error_class": error_class.value, "failure_level": level}
    if error is not None:
        fields["error_type"] = type(error).__name__
        if error.__cause__ is not None:
            fields["cause_type"] = type(error.__cause__).__name__
        details = details or str(error)
    if details:
        fields["details"] = sanitize(details)
    # A wrong patient ID is the user's mistake, and a paused feature is the operator's choice:
    # neither is a system failure
    severity = (logging.WARNING if level == "tool" or error_class in _CALLER_MISTAKES | _DELIBERATE_REFUSALS
                else logging.ERROR)
    # An unexpected error also gets its stack (sanitized by the formatter)
    stack = error if error is not None and error_class is ErrorClass.INTERNAL else None
    log_event(logging.getLogger(component), severity, f"{level}_failed",
              f"{level} failed: {error_class.value}", exc_info=stack, **fields)
