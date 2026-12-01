"""Login: passwords, the admin's patient list and switch, and session tokens.
HAPI is replaced by stubs of application.records; the password table by the fake of conftest.py."""
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from application import passwords, records, sessions
from conftest import ADMIN_PASSWORD, DEMO_PASSWORD, FakePasswordsStore
from main import app

SESSION_SECRET = "test-session-secret-of-at-least-32-chars"
PATIENTS = {"patient-b": "Bob Example, gender male", "patient-a": "Ada Example, gender female"}
LOGIN_FAILED = {"detail": "Wrong patient ID or password.", "error_class": "login_failed"}


def hapi_down(*args: object) -> None:
    raise records.RecordsUnavailableError("connection refused")


def token(role: str, patient_id: str = "patient-a") -> dict[str, str]:
    return {"X-MAP-Session": sessions.issue(role, patient_id)[0]}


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


def login(client: TestClient, **body: str):
    return client.post("/api/v1/auth/login", json=body)


# ---------- the patient list ----------

def test_patients_are_listed_by_label_for_an_admin(client: TestClient) -> None:
    response = client.get("/api/v1/auth/patients", headers=token("admin"))

    assert response.status_code == 200
    assert response.json() == [
        {"patient_id": "patient-a", "label": "Ada Example, gender female"},
        {"patient_id": "patient-b", "label": "Bob Example, gender male"},
    ]


def test_the_patient_list_needs_a_session(client: TestClient) -> None:
    response = client.get("/api/v1/auth/patients")

    assert response.status_code == 401


def test_a_patient_session_cannot_list_patients(client: TestClient) -> None:
    response = client.get("/api/v1/auth/patients", headers=token("patient"))

    assert response.status_code == 403
    assert response.json() == {"detail": "Admins only."}


def test_patients_answer_503_when_hapi_is_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, "list_patients", hapi_down)

    response = client.get("/api/v1/auth/patients", headers=token("admin"))

    assert response.status_code == 503
    assert "connection refused" not in response.text


# ---------- patient login ----------

def test_a_patient_logs_in_with_the_demo_password(client: TestClient) -> None:
    before = datetime.now(UTC)

    response = login(client, role="patient", patient_id="patient-b", password=DEMO_PASSWORD)

    assert response.status_code == 200
    body = response.json()
    assert (body["role"], body["patient_id"], body["label"]) == ("patient", "patient-b", "Bob Example, gender male")
    session = sessions.read(body["token"])
    assert (session.role, session.patient_id) == ("patient", "patient-b")
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert expires_at == session.expires_at
    assert expires_at.utcoffset() == timedelta(0)
    assert before + timedelta(hours=7, minutes=59) < expires_at <= before + timedelta(hours=8, seconds=1)


def test_a_patient_with_its_own_password_must_give_it(client: TestClient) -> None:
    passwords.set_patient_password("patient-a", "my-own-long-password")

    own = login(client, role="patient", patient_id="patient-a", password="my-own-long-password")
    demo = login(client, role="patient", patient_id="patient-a", password=DEMO_PASSWORD)

    assert own.status_code == 200
    assert demo.status_code == 401


def test_a_wrong_password_and_an_unknown_id_get_the_same_401(client: TestClient) -> None:
    wrong = login(client, role="patient", patient_id="patient-a", password="wrong-password")
    unknown = login(client, role="patient", patient_id="patient-z", password=DEMO_PASSWORD)
    unknown_wrong = login(client, role="patient", patient_id="patient-z", password="wrong-password")

    for response in (wrong, unknown, unknown_wrong):
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "APIKey"
        assert response.json() == LOGIN_FAILED | {"trace_id": response.headers["X-Trace-ID"]}


def test_the_admin_password_does_not_open_a_patient(client: TestClient) -> None:
    response = login(client, role="patient", patient_id="patient-a", password=ADMIN_PASSWORD)

    assert response.status_code == 401


def test_a_wrong_password_never_asks_hapi(client: TestClient, looked_up: list[str]) -> None:
    login(client, role="patient", patient_id="patient-a", password="wrong-password")

    assert looked_up == []


def test_login_strips_a_pasted_patient_id_but_not_the_password(client: TestClient, looked_up: list[str]) -> None:
    response = login(client, role="patient", patient_id=" patient-a\n", password=DEMO_PASSWORD)
    padded = login(client, role="patient", patient_id="patient-a", password=DEMO_PASSWORD + " ")

    assert response.status_code == 200
    assert response.json()["patient_id"] == "patient-a"
    assert looked_up == ["patient-a"]
    assert padded.status_code == 401


@pytest.mark.parametrize("body", [
    {"role": "doctor", "patient_id": "patient-a", "password": "x"},
    {"patient_id": "patient-a", "password": "x"},
    {"role": "patient", "password": "x"},                                   # a patient needs an ID
    {"role": "patient", "patient_id": "   ", "password": "x"},
    {"role": "patient", "patient_id": "patient-a"},                         # no password
    {"role": "patient", "patient_id": "patient-a", "password": ""},
    {"role": "patient", "patient_id": "patient-a", "password": "x" * 129},
    {"role": "admin", "patient_id": "   ", "password": "x"},
    {"role": "admin"},
])
def test_login_refuses_an_invalid_request(client: TestClient, looked_up: list[str], body: dict[str, str]) -> None:
    response = client.post("/api/v1/auth/login", json=body)

    assert response.status_code == 422
    assert looked_up == []


def test_a_422_does_not_echo_the_password(client: TestClient) -> None:
    secret = "s3cret-" + "x" * 130

    response = login(client, role="patient", patient_id="patient-a", password=secret)

    assert response.status_code == 422
    assert secret not in response.text and "input" not in response.text


def test_login_answers_503_when_hapi_is_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, "patient_label", hapi_down)

    response = login(client, role="patient", patient_id="patient-a", password=DEMO_PASSWORD)

    assert response.status_code == 503
    assert "connection refused" not in response.text


def test_login_answers_503_when_the_database_is_down(client: TestClient, passwords_store: FakePasswordsStore,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(patient_id: str) -> None:
        raise psycopg.OperationalError("connection refused to 10.0.0.9")
    monkeypatch.setattr(passwords_store, "get_hash", broken)

    response = login(client, role="patient", patient_id="patient-a", password=DEMO_PASSWORD)

    assert response.status_code == 503
    assert response.json()["error_class"] == "postgres_unavailable"
    assert "10.0.0.9" not in response.text


# ---------- admin login ----------

def test_the_admin_logs_in_as_the_given_patient(client: TestClient) -> None:
    response = login(client, role="admin", patient_id="patient-b", password=ADMIN_PASSWORD)

    assert response.status_code == 200
    body = response.json()
    assert (body["role"], body["patient_id"]) == ("admin", "patient-b")
    assert sessions.read(body["token"]).role == "admin"


def test_the_admin_without_a_patient_gets_the_first_one_by_label(client: TestClient) -> None:
    response = login(client, role="admin", password=ADMIN_PASSWORD)

    assert response.status_code == 200
    assert response.json()["patient_id"] == "patient-a"


def test_the_admin_with_a_wrong_password_gets_401(client: TestClient) -> None:
    response = login(client, role="admin", password=DEMO_PASSWORD)

    assert response.status_code == 401
    assert response.json()["detail"] == "Wrong password."
    assert response.json()["error_class"] == "login_failed"


def test_the_admin_asking_for_an_unknown_patient_gets_404(client: TestClient) -> None:
    response = login(client, role="admin", patient_id="patient-z", password=ADMIN_PASSWORD)

    assert response.status_code == 404
    assert response.json()["error_class"] == "patient_not_found"


def test_the_admin_gets_404_when_there_are_no_patients(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, "list_patients", lambda: [])

    response = login(client, role="admin", password=ADMIN_PASSWORD)

    assert response.status_code == 404
    assert response.json()["detail"] == "There are no patients yet."


def test_the_admin_login_answers_503_when_hapi_is_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, "list_patients", hapi_down)

    response = login(client, role="admin", password=ADMIN_PASSWORD)

    assert response.status_code == 503


# ---------- switch ----------

def test_the_admin_switches_patient_and_keeps_the_expiry(client: TestClient) -> None:
    first = login(client, role="admin", patient_id="patient-a", password=ADMIN_PASSWORD).json()
    session = sessions.read(first["token"])

    response = client.post("/api/v1/auth/switch", json={"patient_id": " patient-b "},
                           headers={"X-MAP-Session": first["token"]})

    assert response.status_code == 200
    body = response.json()
    assert (body["role"], body["patient_id"], body["label"]) == ("admin", "patient-b", "Bob Example, gender male")
    assert datetime.fromisoformat(body["expires_at"]) == session.expires_at
    assert sessions.read(body["token"]).expires_at == session.expires_at


def test_a_patient_session_cannot_switch(client: TestClient, looked_up: list[str]) -> None:
    response = client.post("/api/v1/auth/switch", json={"patient_id": "patient-b"}, headers=token("patient"))

    assert response.status_code == 403
    assert looked_up == []


def test_switch_needs_a_session(client: TestClient) -> None:
    assert client.post("/api/v1/auth/switch", json={"patient_id": "patient-b"}).status_code == 401


def test_switching_to_an_unknown_patient_gets_404(client: TestClient) -> None:
    response = client.post("/api/v1/auth/switch", json={"patient_id": "patient-z"}, headers=token("admin"))

    assert response.status_code == 404
    assert response.json()["error_class"] == "patient_not_found"


def test_switch_answers_503_when_hapi_is_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, "patient_label", hapi_down)

    response = client.post("/api/v1/auth/switch", json={"patient_id": "patient-b"}, headers=token("admin"))

    assert response.status_code == 503


@pytest.mark.parametrize("body", [{}, {"patient_id": "  "}])
def test_switch_refuses_an_invalid_request(client: TestClient, body: dict[str, str]) -> None:
    assert client.post("/api/v1/auth/switch", json=body, headers=token("admin")).status_code == 422
