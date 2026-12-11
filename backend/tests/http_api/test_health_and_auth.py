"""Health, login, the admin's patient list and switch (4 routes). Read-only."""
import os

import httpx
import pytest


def test_health_answers_200(client: httpx.Client) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.public
def test_the_patient_logs_in_as_themself(client: httpx.Client, patient_id: str) -> None:
    response = client.post("/api/v1/auth/login", json={
        "role": "patient", "patient_id": patient_id, "password": os.environ["MAP_HTTP_PATIENT_PASSWORD"]})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["role"] == "patient" and body["patient_id"] == patient_id and body["token"]


def test_a_wrong_password_or_an_unknown_id_gets_the_same_401(client: httpx.Client, patient_id: str) -> None:
    wrong_password = client.post("/api/v1/auth/login", json={
        "role": "patient", "patient_id": patient_id, "password": "not-the-password-at-all"})
    unknown_id = client.post("/api/v1/auth/login", json={
        "role": "patient", "patient_id": "no-such-patient-0000", "password": "not-the-password-at-all"})
    wrong_admin = client.post("/api/v1/auth/login", json={"role": "admin", "password": "not-the-password-at-all"})

    assert wrong_password.status_code == unknown_id.status_code == wrong_admin.status_code == 401
    assert wrong_password.json()["detail"] == unknown_id.json()["detail"]


@pytest.mark.public
def test_the_admin_lists_the_patients_and_switches_to_one(client: httpx.Client, log_in, patient_id: str) -> None:
    admin = log_in("admin", os.environ["MAP_HTTP_ADMIN_PASSWORD"])   # no patient: the first one

    listed = client.get("/api/v1/auth/patients", headers=admin)
    assert listed.status_code == 200, listed.text
    assert patient_id in [option["patient_id"] for option in listed.json()]

    switched = client.post("/api/v1/auth/switch", json={"patient_id": patient_id}, headers=admin)
    assert switched.status_code == 200, switched.text
    assert switched.json()["patient_id"] == patient_id and switched.json()["role"] == "admin"


@pytest.mark.public
def test_a_patient_cannot_use_the_admin_routes(client: httpx.Client, patient: dict, patient_id: str) -> None:
    assert client.get("/api/v1/auth/patients", headers=patient).status_code == 403
    assert client.post("/api/v1/auth/switch", json={"patient_id": patient_id}, headers=patient).status_code == 403


@pytest.mark.public
def test_no_session_gets_401(client: httpx.Client) -> None:
    assert client.get("/api/v1/me/records").status_code == 401
    assert client.get("/api/v1/auth/patients").status_code == 401
    assert client.get("/api/v1/me/records", headers={"X-MAP-Session": "not-a-token"}).status_code == 401
