"""Login: the patient list and session tokens. HAPI is replaced by stubs of application.records."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from application import records, sessions
from main import app

SESSION_SECRET = "test-session-secret-of-at-least-32-chars"
PATIENTS = {"patient-b": "Bob Example, gender male", "patient-a": "Ada Example, gender female"}


def hapi_down(*args: object) -> None:
    raise records.RecordsUnavailableError("connection refused")


@pytest.fixture
def looked_up(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The patient IDs login asked HAPI about."""
    asked: list[str] = []

    def patient_label(patient_id: str) -> str | None:
        asked.append(patient_id)
        return PATIENTS.get(patient_id)

    monkeypatch.setenv("SESSION_SECRET", SESSION_SECRET)
    # records.list_patients() sorts by label
    monkeypatch.setattr(records, "list_patients", lambda: sorted(PATIENTS.items(), key=lambda p: p[1]))
    monkeypatch.setattr(records, "patient_label", patient_label)
    return asked


@pytest.fixture
def client(looked_up: list[str]) -> TestClient:
    return TestClient(app)


def test_patients_are_listed_by_label_without_a_token(client: TestClient) -> None:
    response = client.get("/api/v1/auth/patients")

    assert response.status_code == 200
    assert response.json() == [
        {"patient_id": "patient-a", "label": "Ada Example, gender female"},
        {"patient_id": "patient-b", "label": "Bob Example, gender male"},
    ]


def test_patients_answer_503_when_hapi_is_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, "list_patients", hapi_down)

    response = client.get("/api/v1/auth/patients")

    assert response.status_code == 503
    assert "connection refused" not in response.text


@pytest.mark.parametrize("role", ["patient", "admin"])
def test_login_gives_a_token_for_that_patient(client: TestClient, role: str) -> None:
    before = datetime.now(UTC)

    response = client.post("/api/v1/auth/login", json={"role": role, "patient_id": "patient-b"})

    assert response.status_code == 200
    body = response.json()
    assert (body["role"], body["patient_id"], body["label"]) == (role, "patient-b", "Bob Example, gender male")
    session = sessions.read(body["token"])
    assert (session.role, session.patient_id) == (role, "patient-b")
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert expires_at == session.expires_at
    assert expires_at.utcoffset() == timedelta(0)
    assert before + timedelta(hours=7, minutes=59) < expires_at <= before + timedelta(hours=8, seconds=1)


def test_login_strips_a_pasted_patient_id(client: TestClient, looked_up: list[str]) -> None:
    response = client.post("/api/v1/auth/login", json={"role": "patient", "patient_id": " patient-a\n"})

    assert response.status_code == 200
    assert response.json()["patient_id"] == "patient-a"
    assert looked_up == ["patient-a"]


def test_login_refuses_an_unknown_patient(client: TestClient) -> None:
    response = client.post("/api/v1/auth/login", json={"role": "patient", "patient_id": "patient-z"})

    assert response.status_code == 404
    assert response.json() == {"detail": "No such patient.", "error_class": "patient_not_found",
                               "trace_id": response.headers["X-Trace-ID"]}


@pytest.mark.parametrize("body", [
    {"role": "doctor", "patient_id": "patient-a"},
    {"patient_id": "patient-a"},
    {"role": "patient"},
    {"role": "patient", "patient_id": "   "},
])
def test_login_refuses_an_invalid_request(client: TestClient, looked_up: list[str],
                                          body: dict[str, str]) -> None:
    response = client.post("/api/v1/auth/login", json=body)

    assert response.status_code == 422
    assert looked_up == []


def test_login_answers_503_when_hapi_is_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, "patient_label", hapi_down)

    response = client.post("/api/v1/auth/login", json={"role": "patient", "patient_id": "patient-a"})

    assert response.status_code == 503
    assert "connection refused" not in response.text
