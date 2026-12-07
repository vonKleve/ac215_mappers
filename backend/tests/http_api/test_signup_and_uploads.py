"""Sign-up and uploads (4 routes). Marked `writes`: each run creates a patient, which stays.

The new patient starts empty, gets the e2e fixture bundle uploaded (MAP_HTTP_BUNDLE overrides it),
and deletes it again. No step calls the language model: a patient without records gets a fixed
answer, and the record search is checked through the admin route instead of the chat.
"""
import json
import os
import uuid
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.writes

BUNDLE = Path(os.environ.get("MAP_HTTP_BUNDLE") or Path(__file__).resolve().parents[3] / "e2e/fixtures/bundle.json")
PASSWORD = f"http-suite-{uuid.uuid4().hex}"   # a new one each run; at least 15 characters
NO_RECORDS = "There are no records in your file yet"


@pytest.fixture(scope="module")
def new_patient(client: httpx.Client, log_in) -> dict:
    created = client.post("/api/v1/patients", json={"given": "Http", "family": "Suite", "birth_date": "1980-01-01",
                                                    "gender": "unknown", "password": PASSWORD})
    assert created.status_code == 201, created.text
    patient_id = created.json()["patient_id"]
    assert uuid.UUID(patient_id)
    return {"patient_id": patient_id, "headers": log_in("patient", PASSWORD, patient_id)}


def ask(client: httpx.Client, headers: dict, question: str) -> str:
    response = client.post("/api/v1/me/ask", headers=headers,
                           json={"messages": [{"role": "user", "content": question}]})
    assert response.status_code == 200, response.text
    return response.json()["response"]


def test_sign_up_refuses_a_short_password(client: httpx.Client) -> None:
    response = client.post("/api/v1/patients", json={"given": "Http", "family": "Suite", "birth_date": "1980-01-01",
                                                     "gender": "unknown", "password": "short"})

    assert response.status_code == 422


def test_a_new_patient_starts_with_an_empty_record(client: httpx.Client, new_patient: dict) -> None:
    headers = new_patient["headers"]

    assert client.get("/api/v1/me/records/Condition", headers=headers).json()["records"] == []
    assert client.get("/api/v1/me/documents", headers=headers).json() == []
    assert ask(client, headers, "Which conditions are in my record?").startswith(NO_RECORDS)   # no model call


def test_bad_files_are_refused(client: httpx.Client, new_patient: dict, patient_id: str) -> None:
    headers = new_patient["headers"]
    foreign = {"resourceType": "Condition", "subject": {"reference": f"Patient/{patient_id}"}}

    assert client.post("/api/v1/me/documents", json=foreign, headers=headers).status_code == 422
    assert client.post("/api/v1/me/documents", content=b"hello",
                       headers={**headers, "Content-Type": "text/plain"}).status_code == 415
    assert client.post("/api/v1/me/documents", json={"hello": "world"}, headers=headers).status_code == 422
    assert client.get("/api/v1/me/documents", headers=headers).json() == []


def test_an_upload_is_listed_searchable_and_deleted(client: httpx.Client, new_patient: dict, admin: dict,
                                                    record_ids) -> None:
    headers, me = new_patient["headers"], new_patient["patient_id"]
    bundle = json.loads(BUNDLE.read_bytes())
    expected = sum(e["resource"]["resourceType"] == "Condition" for e in bundle["entry"])

    # Upload: the conditions are loaded under new IDs, the Patient and the Claim are skipped
    response = client.post("/api/v1/me/documents", params={"file_name": BUNDLE.name}, content=BUNDLE.read_bytes(),
                           headers={**headers, "Content-Type": "application/fhir+json"}, timeout=600)
    assert response.status_code == 201, response.text
    upload = response.json()
    assert upload["loaded"].get("Condition") == expected and upload["skipped"].get("Patient") == 1

    # Listed, and in the Records tab under IDs that are not the bundle's
    listed = client.get("/api/v1/me/documents", headers=headers).json()
    assert [item["upload_id"] for item in listed] == [upload["upload_id"]]
    conditions = record_ids(headers, "Condition")
    assert len(conditions) == expected
    bundle_ids = {f"{e['resource']['resourceType']}/{e['resource']['id']}" for e in bundle["entry"]}
    assert not conditions & bundle_ids

    # The record search, the chat's tool, finds them for this patient
    switched = client.post("/api/v1/auth/switch", json={"patient_id": me}, headers=admin)
    assert switched.status_code == 200, switched.text
    found = client.post("/api/v1/rag/search", headers={"X-MAP-Session": switched.json()["token"]},
                        json={"prompt": "conditions diagnoses", "patient_id": me, "top_k": 10})
    assert found.status_code == 200, found.text
    evidence = found.json()["evidence"]
    assert evidence and {item["patient_id"] for item in evidence} == {me}
    found_conditions = {item["source_reference"] for item in evidence if item["resource_type"] == "Condition"}
    assert found_conditions and found_conditions <= conditions

    # Delete: the records go, and the chat is back to its fixed answer
    deleted = client.delete(f"/api/v1/me/documents/{upload['upload_id']}", headers=headers, timeout=600)
    assert deleted.status_code == 204, deleted.text
    assert client.get("/api/v1/me/documents", headers=headers).json() == []
    assert record_ids(headers, "Condition") == set()
    assert ask(client, headers, "Which conditions are in my record?").startswith(NO_RECORDS)
    assert client.delete(f"/api/v1/me/documents/{upload['upload_id']}", headers=headers).status_code == 404
