"""The upload task's acceptance criteria against a running stack (Compose: app, HAPI, Postgres).

Skipped unless these are set, e.g. after `docker compose up` and the demo seed:

    MAP_TEST_API_URL=http://localhost:8000/api/v1
    MAP_TEST_HAPI_URL=http://localhost:8080/fhir
    MAP_TEST_BUNDLE=data/raw/synthea-boston-v2/fhir/<a seeded patient>.json   (under 10 MB)
    MAP_TEST_UPLOADS_DIR=data/uploads    (optional: where Compose keeps the uploaded files)
    MAP_TEST_ADMIN_PASSWORD              (optional: defaults to the one in backend/.env.local-docker)

It signs up a new patient (left in HAPI), uploads the seeded patient's bundle to them, checks the
records, the chat and the original patient, then deletes the upload. The chat step calls Gemini.
"""
import hashlib
import json
import os
import re
from pathlib import Path

import httpx
import pytest

API, HAPI, BUNDLE = (os.environ.get(name) for name in ("MAP_TEST_API_URL", "MAP_TEST_HAPI_URL", "MAP_TEST_BUNDLE"))
UPLOADS_DIR = os.environ.get("MAP_TEST_UPLOADS_DIR")
pytestmark = pytest.mark.skipif(not (API and HAPI and BUNDLE),
                                reason="set MAP_TEST_API_URL, MAP_TEST_HAPI_URL and MAP_TEST_BUNDLE")
# The admin password of backend/.env.local-docker; the new patient gets its own
ADMIN_PASSWORD = os.environ.get("MAP_TEST_ADMIN_PASSWORD", "Testing19Application29-!")
PASSWORD = "upload-tester-password"
FRESH = {"Cache-Control": "no-cache", "Accept": "application/fhir+json"}


def everything(patient_id: str) -> list[dict]:
    resources, url = [], f"{HAPI}/Patient/{patient_id}/$everything?_count=500"
    while url:
        page = httpx.get(url, headers=FRESH, timeout=120).json()
        resources += [e["resource"] for e in page.get("entry", [])]
        url = next((link["url"] for link in page.get("link", []) if link["relation"] == "next"), None)
    return resources


def fingerprint(resources: list[dict]) -> str:
    """The resources' content, without what HAPI changes on every write."""
    def clean(r: dict) -> dict:
        r = json.loads(json.dumps(r))
        r.get("meta", {}).pop("lastUpdated", None)
        return r
    return hashlib.sha256(json.dumps(sorted((clean(r) for r in resources), key=lambda r: (r["resourceType"], r["id"])),
                                     sort_keys=True).encode()).hexdigest()


def ask(headers: dict, question: str) -> str | None:
    """The chat's answer, or None while Gemini is unavailable (a 502/503 the app classifies as such)."""
    response = httpx.post(f"{API}/me/ask", headers=headers, timeout=300,
                          json={"messages": [{"role": "user", "content": question}]})
    if response.status_code in (502, 503) and response.json().get("error_class") in ("model_error", "model_quota"):
        return None
    assert response.status_code == 200, response.text
    return response.json()["response"]


@pytest.fixture(scope="module")
def session() -> dict:
    created = httpx.post(f"{API}/patients", json={"given": "Upload", "family": "Tester",
                                                  "birth_date": "1980-01-01", "gender": "unknown",
                                                  "password": PASSWORD}, timeout=60)
    assert created.status_code == 201, created.text
    patient_id = created.json()["patient_id"]
    login = httpx.post(f"{API}/auth/login", json={"role": "patient", "patient_id": patient_id, "password": PASSWORD},
                          timeout=30)
    return {"patient_id": patient_id, "headers": {"X-MAP-Session": login.json()["token"]}}


def test_the_acceptance_criteria(session: dict) -> None:
    headers, me = session["headers"], session["patient_id"]
    data = Path(BUNDLE).read_bytes()
    original_id = next(e["resource"]["id"] for e in json.loads(data)["entry"]
                       if e["resource"]["resourceType"] == "Patient")
    original_before = fingerprint(everything(original_id))
    original_ids = {r["id"] for r in everything(original_id)}

    # A Synthea patient's bundle, uploaded to a new patient ...
    response = httpx.post(f"{API}/me/documents", params={"file_name": Path(BUNDLE).name}, content=data,
                          headers={**headers, "Content-Type": "application/fhir+json"}, timeout=600)
    assert response.status_code == 201, response.text
    upload = response.json()
    assert upload["loaded"].get("Condition", 0) > 0 and upload["skipped"].get("Claim", 0) > 0

    # ... shows up in the Records tab, under new IDs ...
    conditions = httpx.get(f"{API}/me/records/Condition", headers=headers, timeout=60).json()["records"]
    new_ids = {line["id"].split("/")[1] for line in conditions}
    assert len(conditions) == min(upload["loaded"]["Condition"], 50)
    assert not new_ids & original_ids
    listed = httpx.get(f"{API}/me/documents", headers=headers, timeout=30).json()
    assert [u["upload_id"] for u in listed] == [upload["upload_id"]]
    if UPLOADS_DIR:
        assert (Path(UPLOADS_DIR) / "patients" / me / upload["upload_id"] / Path(BUNDLE).name).is_file()

    # ... the record search (the chat's tool) finds them under their new IDs ...
    admin = httpx.post(f"{API}/auth/login", json={"role": "admin", "patient_id": me, "password": ADMIN_PASSWORD},
                         timeout=30).json()["token"]
    found = httpx.post(f"{API}/rag/search", headers={"X-MAP-Session": admin}, timeout=120,
                       json={"prompt": "conditions diagnoses", "patient_id": me, "top_k": 20}).json()["evidence"]
    mine = {r["id"] for r in everything(me)}
    assert found and {e["source_reference"].split("/")[1] for e in found} <= mine
    assert any(e["source_reference"].startswith("Condition/") for e in found)

    # ... and the chat cites its conditions under their new IDs
    unchecked = []
    answer = ask(headers, "Which conditions are in my record? Cite them.")
    if answer is None:
        unchecked.append("the chat cites the uploaded conditions")
    else:
        cited = set(re.findall(r"Condition/([A-Za-z0-9\-]+)", answer))
        assert cited and cited <= mine, answer

    # The original Synthea patient's resources are unchanged
    assert fingerprint(everything(original_id)) == original_before

    # Bad files: another patient's data, not JSON, too large. None adds anything to HAPI.
    count_before = len(everything(me))
    foreign = {"resourceType": "Condition", "subject": {"reference": f"Patient/{original_id}"}}
    assert httpx.post(f"{API}/me/documents", json=foreign, headers=headers).status_code == 422
    assert httpx.post(f"{API}/me/documents", content=b"hello",
                      headers={**headers, "Content-Type": "text/plain"}).status_code == 415
    big = b'{"resourceType":"Bundle","x":"' + b"a" * (10 * 1024 * 1024) + b'"}'
    assert httpx.post(f"{API}/me/documents", content=big, timeout=120,
                      headers={**headers, "Content-Type": "application/json"}).status_code == 413
    assert len(everything(me)) == count_before

    # Deleting the upload removes its resources, its file, and the chat no longer cites them
    assert httpx.delete(f"{API}/me/documents/{upload['upload_id']}", headers=headers, timeout=600).status_code == 204
    assert [r["resourceType"] for r in everything(me)] == ["Patient"]
    tagged = httpx.get(f"{HAPI}/Condition", params={"_tag": f"urn:map:upload|{upload['upload_id']}",
                                                    "_summary": "count"}, headers=FRESH).json()
    assert tagged["total"] == 0
    if UPLOADS_DIR:
        assert not (Path(UPLOADS_DIR) / "patients" / me / upload["upload_id"]).exists()
    answer = ask(headers, "Which conditions are in my record?")   # answered without the model
    assert answer is not None and "no records" in answer and not re.search(r"Condition/", answer)
    assert fingerprint(everything(original_id)) == original_before
    if unchecked:
        pytest.skip(f"Gemini was unavailable; not checked: {', '.join(unchecked)}. Everything else passed.")
