"""Request-level observability: one trace per request, one log line per request, and safe errors.

- Every request except the health check gets a server span (FastAPI's). Its trace ID goes back
  to the caller in the X-Trace-ID header, and on every log line of that request.
- One `request_finished` event per request: method, route, status and duration.
- A failure reaches the caller as a short, safe message with its class and the trace ID, never as
  the internal error text. The details go to the log, under the same trace ID.
"""
import logging
import time

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from application.telemetry import current_trace_id
from domains.observability import ErrorClass, log_event, record_failure

logger = logging.getLogger("map.api")

# Neither traced nor logged: Compose and Cloud Run call it every few seconds
QUIET_PATHS = frozenset({"/health"})
TRACE_HEADER = "X-Trace-ID"

# FastAPI's own OpenTelemetry support (FastAPI(telemetry=...)) opens one server span per
# request, named by its route, and joins the caller's trace (Cloud Run's front end sends one)
FASTAPI_TELEMETRY = {
    "exclude": lambda scope: scope.get("path") in QUIET_PATHS,
    # Its logs hold raw exception messages; record_failure logs failures, sanitized
    "logs": False,
    # Spans for dependencies and serialization: not part of MAP's trace of an answer
    "operation_spans": False,
    # application/telemetry.py adds the exporters; FastAPI's own would send each span twice
    "auto_configure": False,
}

# What the caller sees for each class: an HTTP status and a message that reveals nothing internal
SAFE_RESPONSES: dict[ErrorClass, tuple[int, str]] = {
    ErrorClass.MODEL_QUOTA: (503, "The assistant is busy right now. Try again in a minute."),
    ErrorClass.MODEL_ERROR: (502, "The assistant could not answer right now. Try again."),
    ErrorClass.STEP_LIMIT: (500, "This question needed too many steps. Try a narrower question."),
    ErrorClass.DATABASE_ERROR: (503, "The record search is unavailable right now. Try again in a minute."),
    ErrorClass.POSTGRES_UNAVAILABLE: (503, "The record search is unavailable right now. Try again in a minute."),
    ErrorClass.HAPI_UNAVAILABLE: (503, "The patient records are unavailable (is HAPI running?)."),
    ErrorClass.HAPI_REJECTED: (502, "The record server rejected the request."),
    ErrorClass.PATIENT_NOT_FOUND: (404, "No such patient."),
    ErrorClass.UPLOAD_REJECTED: (422, "This file can't be loaded."),
    ErrorClass.FEATURE_PAUSED: (503, "This feature is paused. Try again later."),
    ErrorClass.DAILY_LIMIT: (429, "Today's question limit is reached. Try again tomorrow."),
    ErrorClass.LOGIN_FAILED: (401, "Wrong patient ID or password."),
    ErrorClass.INTERNAL: (500, "Something went wrong."),
}


class RequestFailure(Exception):
    """Raise it, `from` the original error, to end a request with a classified failure.
    detail and status_code override the class's defaults, for routes with their own wording."""

    def __init__(self, error_class: ErrorClass, *, detail: str | None = None,
                 status_code: int | None = None) -> None:
        default_status, default_detail = SAFE_RESPONSES[error_class]
        self.error_class = error_class
        self.detail = detail or default_detail
        self.status_code = status_code or default_status
        super().__init__(error_class.value)


def failure_response(error_class: ErrorClass, *, detail: str | None = None,
                     status_code: int | None = None) -> JSONResponse:
    default_status, default_detail = SAFE_RESPONSES[error_class]
    # HTTP requires a WWW-Authenticate header on a 401, as in api/dependencies.py
    headers = {"WWW-Authenticate": "APIKey"} if (status_code or default_status) == 401 else None
    return JSONResponse(status_code=status_code or default_status, headers=headers, content={
        "detail": detail or default_detail, "error_class": error_class.value, "trace_id": current_trace_id(),
    })


async def handle_request_failure(request: Request, failure: RequestFailure) -> JSONResponse:
    record_failure(failure.error_class, level="request", component=f"map.api{route_template(request.scope)}",
                   error=failure.__cause__)
    return failure_response(failure.error_class, detail=failure.detail, status_code=failure.status_code)


async def handle_validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    """FastAPI's 422 body, without each error's `input`: it would send a rejected password back."""
    errors = [{key: value for key, value in item.items() if key != "input"} for item in error.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


def route_template(scope: Scope) -> str:
    """The route with its parameters, e.g. /api/v1/me/records/{resource_type}: one name per
    route, whatever the values. FastAPI's route object knows only the part after the prefixes."""
    route, path = getattr(scope.get("route"), "path", None), scope["path"]
    if route is None:
        return path   # no route matched, e.g. a 404
    try:
        resolved = route.format(**(scope.get("path_params") or {}))
    except (KeyError, IndexError, ValueError):
        return path
    return path[: len(path) - len(resolved)] + route if path.endswith(resolved) else path


class RequestTelemetry:
    """ASGI middleware: the trace header and the request log line of each request.

    FastAPI opens the request's server span itself (FASTAPI_TELEMETRY), around this middleware,
    so the span is current here and every span and log line below gets its trace ID.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in QUIET_PATHS:
            await self.app(scope, receive, send)
            return

        method, started = scope["method"], time.perf_counter()
        trace_id = current_trace_id()
        response = {"status": 500, "started": False}

        async def send_with_trace_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                response["status"], response["started"] = message["status"], True
                if trace_id:
                    message = {**message, "headers": [*message.get("headers", []),
                                                      (TRACE_HEADER.lower().encode(), trace_id.encode())]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace_id)
        except Exception as error:  # noqa: BLE001
            # Nothing handled it: an internal failure. The caller still gets a safe answer.
            record_failure(ErrorClass.INTERNAL, level="request", component="map.api", error=error)
            if not response["started"]:
                await failure_response(ErrorClass.INTERNAL)(scope, receive, send_with_trace_id)
        finally:
            route = route_template(scope)
            log_event(logger, logging.INFO, "request_finished", f"{method} {route} {response['status']}",
                      method=method, route=route, status=response["status"],
                      duration_ms=round((time.perf_counter() - started) * 1000, 1))


def install(app: FastAPI) -> None:
    app.add_middleware(RequestTelemetry)
    app.add_exception_handler(RequestFailure, handle_request_failure)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
