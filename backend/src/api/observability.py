"""Request-level observability: one `request_finished` log line per request, with its method,
route, status and duration. The health check gets none.
"""
import logging
import time

from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from domains.observability import log_event

logger = logging.getLogger("map.api")

# Not logged: Compose and Cloud Run call it every few seconds
QUIET_PATHS = frozenset({"/health"})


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
    """ASGI middleware: the request log line of each request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in QUIET_PATHS:
            await self.app(scope, receive, send)
            return

        method, started = scope["method"], time.perf_counter()
        response = {"status": 500}

        async def send_with_status(message: Message) -> None:
            if message["type"] == "http.response.start":
                response["status"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        finally:
            route = route_template(scope)
            log_event(logger, logging.INFO, "request_finished", f"{method} {route} {response['status']}",
                      method=method, route=route, status=response["status"],
                      duration_ms=round((time.perf_counter() - started) * 1000, 1))


def install(app: FastAPI) -> None:
    app.add_middleware(RequestTelemetry)
