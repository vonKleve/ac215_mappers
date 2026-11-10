"""Request-level observability: one trace per request, and one log line per request.

- Every request except the health check gets a server span (FastAPI's). Its trace ID goes back
  to the caller in the X-Trace-ID header, and on every log line of that request.
- One `request_finished` event per request: method, route, status and duration.
"""
import logging
import time

from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from application.telemetry import current_trace_id
from domains.observability import log_event

logger = logging.getLogger("map.api")

# Neither traced nor logged: Compose and Cloud Run call it every few seconds
QUIET_PATHS = frozenset({"/health"})
TRACE_HEADER = "X-Trace-ID"

# FastAPI's own OpenTelemetry support (FastAPI(telemetry=...)) opens one server span per
# request, named by its route, and joins the caller's trace (Cloud Run's front end sends one)
FASTAPI_TELEMETRY = {
    "exclude": lambda scope: scope.get("path") in QUIET_PATHS,
    # Its logs hold raw exception messages, which can hold private details
    "logs": False,
    # Spans for dependencies and serialization: not part of MAP's trace of an answer
    "operation_spans": False,
    # application/telemetry.py adds the exporters; FastAPI's own would send each span twice
    "auto_configure": False,
}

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
        response = {"status": 500}

        async def send_with_trace_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                response["status"] = message["status"]
                if trace_id:
                    message = {**message, "headers": [*message.get("headers", []),
                                                      (TRACE_HEADER.lower().encode(), trace_id.encode())]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace_id)
        finally:
            route = route_template(scope)
            log_event(logger, logging.INFO, "request_finished", f"{method} {route} {response['status']}",
                      method=method, route=route, status=response["status"],
                      duration_ms=round((time.perf_counter() - started) * 1000, 1))


def install(app: FastAPI) -> None:
    app.add_middleware(RequestTelemetry)
