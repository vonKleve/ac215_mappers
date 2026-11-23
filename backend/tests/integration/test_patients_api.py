"""POST /api/v1/patients: sign-up. HAPI is an httpx.MockTransport; the index is a no-op fake."""
import json
import logging
import uuid
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from adapters.fhir.hapi_client import HapiFhirClient
from application import patients, wiring
from main import app

SESSION_SECRET = "test-session-secret-of-at-least-32-chars"
VALID = {"given": "Ada", "family": "Lovelace", "birth_date": "1990-12-10", "gender": "female"}


class FakeHapi:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 201
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused to 10.0.0.5", request=request)
        return httpx.Response(self.status, json=json.loads(request.content) if self.status < 400 else {})


@pytest.fixture
def hapi(monkeypatch: pytest.MonkeyPatch) -> FakeHapi:
    fake = FakeHapi()
    client = HapiFhirClient("http://hapi.test/fhir", transport=httpx.MockTransport(fake))
    monkeypatch.setenv("SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setattr(wiring, "api_hapi_client", lambda: client)
    monkeypatch.setattr(patients, "index_patient", lambda patient: True)
    return fake


@pytest.fixture
def client(hapi: FakeHapi) -> TestClient:
    return TestClient(app)


def test_sign_up_creates_the_patient_and_returns_its_id(client: TestClient, hapi: FakeHapi) -> None:
    response = client.post("/api/v1/patients", json=VALID)

    assert response.status_code == 201
    body = response.json()
    assert uuid.UUID(body["patient_id"])
    assert body["label"] == "Ada Lovelace, gender female, born 1990-12-10"
    assert [(r.method, r.url.path) for r in hapi.requests] == [("PUT", f"/fhir/Patient/{body['patient_id']}")]


def test_sign_up_needs_no_session(client: TestClient) -> None:
    assert client.post("/api/v1/patients", json=VALID, headers={"X-MAP-Session": "not-a-token"}).status_code == 201


def test_names_are_stripped(client: TestClient, hapi: FakeHapi) -> None:
    response = client.post("/api/v1/patients", json={**VALID, "given": "  Ada ", "family": "Lovelace\n"})

    assert response.status_code == 201
    assert json.loads(hapi.requests[0].content)["name"][0] == {"use": "official", "given": ["Ada"],
                                                                "family": "Lovelace"}


@pytest.mark.parametrize("change", [
    {"given": ""},
    {"given": "   "},
    {"family": ""},
    {"family": "x" * 101},
    {"birth_date": (date.today() + timedelta(days=1)).isoformat()},
    {"birth_date": "not-a-date"},
    {"gender": "robot"},
    {"gender": "Female"},
    {"patient_id": "chosen-by-client"},   # the ID is never the caller's choice
])
def test_invalid_input_is_refused_and_creates_nothing(client: TestClient, hapi: FakeHapi, change: dict) -> None:
    response = client.post("/api/v1/patients", json={**VALID, **change})

    assert response.status_code == 422
    assert hapi.requests == []


@pytest.mark.parametrize("missing", ["given", "family", "birth_date", "gender"])
def test_every_field_is_required(client: TestClient, hapi: FakeHapi, missing: str) -> None:
    response = client.post("/api/v1/patients", json={k: v for k, v in VALID.items() if k != missing})

    assert response.status_code == 422
    assert hapi.requests == []


def test_a_100_character_name_and_todays_birth_date_are_allowed(client: TestClient) -> None:
    body = {**VALID, "given": "x" * 100, "birth_date": date.today().isoformat()}

    assert client.post("/api/v1/patients", json=body).status_code == 201


def test_hapi_down_answers_503_without_internal_details(client: TestClient, hapi: FakeHapi) -> None:
    hapi.down = True

    response = client.post("/api/v1/patients", json=VALID)

    assert response.status_code == 503
    assert response.json()["error_class"] == "hapi_unavailable"
    assert "10.0.0.5" not in response.text


def test_hapi_refusing_the_patient_answers_502(client: TestClient, hapi: FakeHapi) -> None:
    hapi.status = 400

    response = client.post("/api/v1/patients", json=VALID)

    assert response.status_code == 502
    assert response.json()["error_class"] == "hapi_rejected"


def test_the_new_patient_can_log_in(client: TestClient, hapi: FakeHapi, monkeypatch: pytest.MonkeyPatch) -> None:
    created = client.post("/api/v1/patients", json=VALID).json()
    stored = json.loads(hapi.requests[0].content)
    monkeypatch.setattr(wiring, "api_hapi_client", lambda: HapiFhirClient(
        "http://hapi.test/fhir", transport=httpx.MockTransport(lambda request: httpx.Response(200, json=stored))))

    login = client.post("/api/v1/auth/login", json={"role": "patient", "patient_id": created["patient_id"]})

    assert login.status_code == 200
    assert login.json()["label"] == created["label"]


def test_logs_and_spans_of_a_sign_up_hold_no_name_or_birth_date(client: TestClient, caplog, spans) -> None:
    caplog.set_level(logging.DEBUG)
    body = {**VALID, "given": "Zebulon", "family": "Quixote", "birth_date": "1931-07-04"}

    response = client.post("/api/v1/patients", json=body)

    assert response.status_code == 201
    logged = "\n".join(f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in caplog.records)
    traced = "\n".join(f"{s.name} {dict(s.attributes or {})}" for s in spans.get_finished_spans())
    for secret in ("Zebulon", "Quixote", "1931-07-04", response.json()["patient_id"]):
        assert secret not in logged
        assert secret not in traced
    assert any("map.patient_ref" in (s.attributes or {}) for s in spans.get_finished_spans())
