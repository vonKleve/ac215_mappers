"""The HTTP API suite: every route called over real HTTP on a running stack.

The same tests run in two places (see README.md in this folder):

- on a pull request, against the Compose stack with the stub model: every test;
- after each deploy (.github/workflows/cd.yml), with the real model, only the tests without the
  `writes` marker: `pytest -m "not writes"` through `kubectl port-forward` to app, then
  `pytest -m "public and not writes"` through the public URL.

Skipped unless MAP_HTTP_API_URL is set. The settings:

    MAP_HTTP_API_URL           the app's root, e.g. http://localhost:8000 (no /api/v1)
    MAP_HTTP_ADMIN_PASSWORD    the admin's password
    MAP_HTTP_PATIENT_ID        a patient with records (CI: the fixture patient)
    MAP_HTTP_PATIENT_PASSWORD  that patient's password (for a seeded patient, the demo password)
    MAP_HTTP_ID_TOKEN          optional: a Google identity token, for an app that is private on
                               Cloud Run (sent as "Authorization: Bearer ...")

Tests marked `writes` create a patient and upload records, so they never run on the deployed stack.
Tests marked `public` call only the routes the frontend's nginx forwards
(frontend/nginx/default.conf.template), and log in at most three times, under nginx's limit.
Only test_ask.py calls the language model, once.
"""
import os
from collections.abc import Callable, Iterator

import httpx
import pytest

API_URL = os.environ.get("MAP_HTTP_API_URL", "").rstrip("/")
SETTINGS = ("MAP_HTTP_ADMIN_PASSWORD", "MAP_HTTP_PATIENT_ID", "MAP_HTTP_PATIENT_PASSWORD")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "writes: creates patients or records; never run on the deployed stack")
    config.addinivalue_line("markers", "public: calls only routes the public frontend forwards to app")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    here = os.path.dirname(__file__)
    if API_URL:
        missing = [name for name in SETTINGS if not os.environ.get(name)]
        if missing:
            raise pytest.UsageError(f"MAP_HTTP_API_URL is set, so these are needed too: {', '.join(missing)}")
        return
    skip = pytest.mark.skip(reason="set MAP_HTTP_API_URL to run the HTTP API suite against a running stack")
    for item in items:
        if str(item.path).startswith(here):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def client() -> Iterator[httpx.Client]:
    headers = {}
    if token := os.environ.get("MAP_HTTP_ID_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    with httpx.Client(base_url=API_URL, headers=headers, timeout=120) as http:
        yield http


@pytest.fixture(scope="session")
def patient_id() -> str:
    return os.environ["MAP_HTTP_PATIENT_ID"]


def _login(client: httpx.Client, role: str, password: str, patient_id: str | None = None) -> dict[str, str]:
    """The session header for a login, which must succeed."""
    body = {"role": role, "password": password}
    if patient_id is not None:
        body["patient_id"] = patient_id
    response = client.post("/api/v1/auth/login", json=body)
    assert response.status_code == 200, response.text
    return {"X-MAP-Session": response.json()["token"]}


@pytest.fixture(scope="session")
def patient(client: httpx.Client, patient_id: str) -> dict[str, str]:
    """The session header of the patient with records."""
    return _login(client, "patient", os.environ["MAP_HTTP_PATIENT_PASSWORD"], patient_id)


@pytest.fixture(scope="session")
def admin(client: httpx.Client, patient_id: str) -> dict[str, str]:
    """The admin's session header, on the patient with records."""
    return _login(client, "admin", os.environ["MAP_HTTP_ADMIN_PASSWORD"], patient_id)


def _record_ids(client: httpx.Client, headers: dict[str, str], resource_type: str, max_pages: int = 20) -> set[str]:
    """Every "Type/id" the Records tab lists for this type, following the pages."""
    ids: set[str] = set()
    offset: int | None = 0
    pages = 0
    while offset is not None and pages < max_pages:
        response = client.get(f"/api/v1/me/records/{resource_type}", params={"offset": offset}, headers=headers)
        assert response.status_code == 200, response.text
        page = response.json()
        ids |= {record["id"] for record in page["records"]}
        offset, pages = page["next_offset"], pages + 1
    return ids


@pytest.fixture(scope="session")
def log_in(client: httpx.Client) -> Callable[..., dict[str, str]]:
    """log_in(role, password, patient_id=None): the session header for a login that must succeed."""
    return lambda role, password, patient_id=None: _login(client, role, password, patient_id)


@pytest.fixture(scope="session")
def record_ids(client: httpx.Client) -> Callable[[dict[str, str], str], set[str]]:
    """record_ids(headers, resource_type): every "Type/id" the Records tab lists for that type."""
    return lambda headers, resource_type: _record_ids(client, headers, resource_type)
