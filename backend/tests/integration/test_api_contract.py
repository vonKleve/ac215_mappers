"""The API's contract, as docs/milestone-3/api.md states it, checked over the app's own route list.

A new route fails test_the_routes_are_the_documented_ones until it has a row in api.md, and the
session tests cover it without being edited. No route here reaches HAPI, Postgres or Gemini:
each request stops at the session check, at validation, or at a fake.
"""
import re

import pytest
from fastapi.testclient import TestClient

from application import records, sessions
from main import app

SESSION_SECRET = "test-session-secret-of-at-least-32-chars"
NOT_SIGNED_IN = {"detail": "Not signed in, or the session expired."}
TRACE_ID = re.compile(r"[0-9a-f]{32}")

# The endpoints table of api.md: (method, path) -> (request fields, response fields).
# None: no JSON body. /health returns a plain dict, so it has no fields to compare.
DOCUMENTED: dict[tuple[str, str], tuple[set[str] | None, set[str] | None]] = {
    ("GET", "/health"): (None, None),
    ("GET", "/api/v1/auth/patients"): (None, {"patient_id", "label"}),
    ("POST", "/api/v1/auth/login"): ({"role", "patient_id", "password"},
                                     {"token", "expires_at", "role", "patient_id", "label"}),
    ("POST", "/api/v1/auth/switch"): ({"patient_id"}, {"token", "expires_at", "role", "patient_id", "label"}),
    ("POST", "/api/v1/patients"): ({"given", "family", "birth_date", "gender", "password"},
                                   {"patient_id", "label"}),
    ("GET", "/api/v1/me/records"): (None, {"types"}),
    ("GET", "/api/v1/me/records/{resource_type}"): (None, {"resource_type", "offset", "records", "next_offset"}),
    ("POST", "/api/v1/me/ask"): ({"messages"}, {"response"}),
    # The upload body is the FHIR JSON file itself, not fields of MAP's
    ("POST", "/api/v1/me/documents"): (None, {"upload_id", "file_name", "status", "loaded", "skipped"}),
    ("GET", "/api/v1/me/documents"): (None, {"upload_id", "file_name", "created_at", "status", "resources"}),
    ("DELETE", "/api/v1/me/documents/{upload_id}"): (None, None),   # 204, no body
    ("POST", "/api/v1/rag/query"): ({"prompt", "patient_id", "top_k"},
                                    {"status", "answer", "evidence", "warnings", "query_metadata"}),
    ("POST", "/api/v1/rag/search"): ({"prompt", "patient_id", "top_k"},
                                     {"evidence", "delivered_chunk_ids", "context_char_budget", "query_metadata",
                                      "warnings"}),
    ("POST", "/api/v1/rag/chunks"): ({"patient_id", "record_ids"}, {"dataset_id", "chunks"}),
}
# Callable without a session
PUBLIC = {("GET", "/health"), ("POST", "/api/v1/auth/login"), ("POST", "/api/v1/patients")}
# Auth routes that need an admin session
ADMIN_AUTH_ROUTES = {"/api/v1/auth/patients", "/api/v1/auth/switch"}
# The body each route gets in these tests: valid, so only the session decides the answer
BODIES = {
    "/api/v1/me/ask": {"messages": [{"role": "user", "content": "Hi"}]},
    "/api/v1/auth/switch": {"patient_id": "patient-b"},
    "/api/v1/rag/query": {"prompt": "Question", "patient_id": "patient-a"},
    "/api/v1/rag/search": {"prompt": "Question", "patient_id": "patient-a"},
    "/api/v1/rag/chunks": {"patient_id": "patient-a", "record_ids": ["Observation/obs-a"]},
}

# The app's own endpoints, from its schema: FastAPI keeps included routers out of app.routes.
# A route with include_in_schema=False would be missing here, as it is from /docs.
OPENAPI = app.openapi()
ROUTES = sorted((method.upper(), path) for path, operations in OPENAPI["paths"].items()
                for method in operations if method in {"get", "post", "put", "patch", "delete"})


def url(path: str) -> str:
    return path.replace("{resource_type}", "Condition")


def session(role: str) -> dict[str, str]:
    return {"X-MAP-Session": sessions.issue(role, "patient-a")[0]}


@pytest.fixture(autouse=True)
def session_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SESSION_SECRET", SESSION_SECRET)


def test_the_routes_are_the_documented_ones() -> None:
    # A new route needs a row in docs/milestone-3/api.md, and a place in PUBLIC if it needs no session
    assert set(ROUTES) == set(DOCUMENTED)


@pytest.mark.parametrize(("method", "path"), [route for route in ROUTES if route not in PUBLIC])
@pytest.mark.parametrize("token", [None, "not-a-token"])
def test_every_route_but_the_public_ones_needs_a_session(method: str, path: str, token: str | None) -> None:
    headers = {"X-MAP-Session": token} if token else {}

    response = TestClient(app).request(method, url(path), json=BODIES.get(path), headers=headers)

    assert response.status_code == 401
    assert response.json() == NOT_SIGNED_IN


@pytest.mark.parametrize(("method", "path"), [route for route in ROUTES if route[1].startswith("/api/v1/rag/")
                                                          or route[1] in ADMIN_AUTH_ROUTES])
def test_a_patient_session_cannot_reach_the_admin_routes(method: str, path: str) -> None:
    response = TestClient(app, headers=session("patient")).request(method, path, json=BODIES.get(path))

    assert response.status_code == 403
    assert response.json() == {"detail": "Admins only."}


@pytest.mark.parametrize(("method", "path"), [route for route, (request, _) in DOCUMENTED.items() if request])
def test_request_bodies_have_the_documented_fields(method: str, path: str) -> None:
    schema = OPENAPI["paths"][path][method.lower()]["requestBody"]["content"]["application/json"]["schema"]

    assert fields(schema) == DOCUMENTED[(method, path)][0]


@pytest.mark.parametrize(("method", "path"), [route for route, (_, response) in DOCUMENTED.items() if response])
def test_responses_have_the_documented_fields(method: str, path: str) -> None:
    responses = OPENAPI["paths"][path][method.lower()]["responses"]
    success = next(code for code in responses if code.startswith("2"))   # 200, or 201 for a create
    schema = responses[success]["content"]["application/json"]["schema"]

    assert fields(schema) == DOCUMENTED[(method, path)][1]


@pytest.mark.parametrize(("method", "path", "role", "body", "status"), [
    ("GET", "/api/v1/me/records", None, None, 401),
    ("POST", "/api/v1/rag/search", "patient", BODIES["/api/v1/rag/search"], 403),
    ("GET", "/api/v1/me/records/Claim", "patient", None, 404),
    ("GET", "/api/v1/no-such-route", None, None, 404),
    ("POST", "/api/v1/auth/login", None, {}, 422),
], ids=["no-session", "patient-on-rag", "unknown-record-type", "unknown-route", "invalid-body"])
def test_caller_errors_carry_a_trace_id_and_only_a_detail(monkeypatch: pytest.MonkeyPatch, method: str, path: str,
                                                          role: str | None, body: dict | None, status: int) -> None:
    monkeypatch.setattr(records, "BROWSABLE_TYPES", {"Condition": "-onset-date"})
    headers = session(role) if role else {}

    response = TestClient(app).request(method, path, json=body, headers=headers)

    assert response.status_code == status
    assert TRACE_ID.fullmatch(response.headers.get("X-Trace-ID", ""))
    assert set(response.json()) == {"detail"}


def test_the_schema_and_its_docs_page_are_served() -> None:
    client = TestClient(app)

    schema = client.get("/openapi.json")
    page = client.get("/docs")

    assert schema.status_code == 200
    assert {path for _, path in DOCUMENTED} <= set(schema.json()["paths"])
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")


def fields(schema: dict) -> set[str]:
    """The top-level fields of a body: an object's, or for a list, its items'."""
    schema = schema.get("items", schema)
    name = schema["$ref"].rsplit("/", 1)[-1]
    return set(OPENAPI["components"]["schemas"][name]["properties"])
