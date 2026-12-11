"""/api/v1/me/documents: upload, list, delete, through the app's own code down to its adapters.

Replaced where the app leaves the process: HAPI is an in-memory server behind an
httpx.MockTransport; the chunk store, the embedding model and the uploads table are in-memory
fakes; uploaded files go to a temporary folder.
"""
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from adapters.files.upload_files import LocalUploadFiles
from adapters.fhir.hapi_client import HapiFhirClient
from adapters.store.uploads_store import UploadRecord
from application import patients, sessions, wiring
from application.reindex import reindex_patient
from ingestion.fhir_upload import UPLOAD_TAG_SYSTEM
from main import app

ME, OTHER = "new-patient", "other-patient"
ENV = {
    "SESSION_SECRET": "test-session-secret-of-at-least-32-chars",
    "FHIR_SERVER_URL": "http://hapi.test/fhir",
    "DATABASE_URL": "postgresql://ehr_app:password@db.test:5432/ehr_db",
    "EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2", "MODEL_CACHE_DIR": "/models",
    "RAG_DATASET_ID": "demo-ds", "RAG_INDEX_VERSION": "unrecorded", "RAG_EMBEDDING_REVISION": "unrecorded",
    "RAG_EMBEDDING_DIMENSION": "384", "RAG_TOP_K": "5", "RAG_MIN_SCORE": "0.0", "RAG_CONTEXT_CHAR_BUDGET": "20000",
}
SECRET_TEXT = "Hypercholesterolemia-MARKER"   # record content that must never reach a log line


def bundle_of_another_system() -> dict:
    """An export as Synthea writes it: its own patient, urn:uuid references, identifier references."""
    return {"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": "urn:uuid:p-77", "resource": {"resourceType": "Patient", "id": "p-77", "gender": "female",
                                                 "name": [{"given": ["Ann"], "family": "Doe"}]}},
        {"fullUrl": "urn:uuid:e-12", "resource": {
            "resourceType": "Encounter", "id": "e-12", "subject": {"reference": "urn:uuid:p-77"},
            "period": {"start": "2024-01-02T10:00:00Z"}, "type": [{"text": "check-up"}],
            "participant": [{"individual": {"reference": "Practitioner?identifier=npi|9", "display": "Dr. Lee"}}]}},
        {"fullUrl": "urn:uuid:c-1", "resource": {
            "resourceType": "Condition", "id": "c-1", "subject": {"reference": "urn:uuid:p-77"},
            "encounter": {"reference": "urn:uuid:e-12"}, "code": {"text": SECRET_TEXT},
            "clinicalStatus": {"text": "active"}, "onsetDateTime": "2024-01-02"}},
        {"fullUrl": "urn:uuid:claim-1", "resource": {"resourceType": "Claim", "id": "claim-1",
                                                     "patient": {"reference": "urn:uuid:p-77"}}},
    ]}


class FakeHapi:
    """HAPI as far as uploads use it: read, PUT/DELETE transactions, search by patient or _tag,
    and Patient/<id>/$everything."""

    def __init__(self) -> None:
        self.resources: dict[str, dict] = {
            f"Patient/{pid}": {"resourceType": "Patient", "id": pid, "meta": {"tag": [patients.SIGN_UP_TAG]},
                               "name": [{"given": ["New"], "family": "Patient"}], "gender": "other",
                               "birthDate": "1990-01-01"}
            for pid in (ME, OTHER)}
        self.transactions: list[dict] = []
        self.refuse_with: int | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/fhir").strip("/")
        if request.method == "POST" and path == "":
            return self.transaction(json.loads(request.content))
        if path.endswith("/$everything"):
            pid = path.split("/")[1]
            return httpx.Response(200, json=searchset([r for r in self.resources.values() if belongs(r, pid)]))
        if "/" in path:
            resource = self.resources.get(path)
            return httpx.Response(200, json=resource) if resource else httpx.Response(404, json={})
        return httpx.Response(200, json=searchset(self.search(path, request.url.params)))

    def transaction(self, bundle: dict) -> httpx.Response:
        if self.refuse_with:
            return httpx.Response(self.refuse_with, json={"resourceType": "OperationOutcome",
                                                          "issue": [{"diagnostics": "refused"}]})
        self.transactions.append(bundle)
        for entry in bundle["entry"]:
            url, method = entry["request"]["url"], entry["request"]["method"]
            if method == "PUT":
                self.resources[url] = entry["resource"]
            elif method == "DELETE":
                self.resources.pop(url, None)
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "transaction-response"})

    def search(self, resource_type: str, params: httpx.QueryParams) -> list[dict]:
        found = [r for key, r in self.resources.items() if key.startswith(f"{resource_type}/")]
        if "_tag" in params:
            system, code = params["_tag"].split("|")
            found = [r for r in found if {"system": system, "code": code} in r.get("meta", {}).get("tag", [])]
        if "patient" in params:
            found = [r for r in found if belongs(r, params["patient"])]
        return found

    def of_type(self, resource_type: str) -> list[dict]:
        return [r for key, r in self.resources.items() if key.startswith(f"{resource_type}/")]


def belongs(resource: dict, patient_id: str) -> bool:
    if resource["resourceType"] == "Patient":
        return resource["id"] == patient_id
    return f"Patient/{patient_id}" in (resource.get("subject", {}).get("reference"),
                                       resource.get("patient", {}).get("reference"))


def searchset(resources: list[dict]) -> dict:
    return {"resourceType": "Bundle", "type": "searchset", "entry": [{"resource": r} for r in resources]}


class FakeIndex:
    """The chunk store and the embedding model."""

    def __init__(self) -> None:
        self.chunks: dict[str, object] = {}
        self.embedded: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.embedded += texts
        return [[1.0] for _ in texts]

    def upsert(self, chunks: list, vectors: list) -> None:
        self.chunks.update({c.id: c for c in chunks})

    def patient_chunk_texts(self, patient_id: str, dataset: str) -> dict[str, str]:
        return {c.id: c.text for c in self.chunks.values() if c.patient_id == patient_id and c.dataset == dataset}

    def delete_ids(self, dataset: str, ids: list[str]) -> int:
        doomed = [i for i in ids if i in self.chunks and self.chunks[i].dataset == dataset]
        for chunk_id in doomed:
            del self.chunks[chunk_id]
        return len(doomed)

    def texts(self, patient_id: str) -> list[str]:
        return [c.text for c in self.chunks.values() if c.patient_id == patient_id]


class FakeUploads:
    def __init__(self) -> None:
        self.rows: dict[str, UploadRecord] = {}

    def add(self, upload_id, patient_id, file_name, format_, status, by_type) -> UploadRecord:
        row = UploadRecord(upload_id, patient_id, file_name, format_, datetime.now(UTC), status,
                           sum(by_type.values()), dict(by_type))
        self.rows[upload_id] = row
        return row

    def list(self, patient_id):
        return sorted((r for r in self.rows.values() if r.patient_id == patient_id),
                      key=lambda r: r.created_at, reverse=True)

    def get(self, upload_id, patient_id):
        row = self.rows.get(upload_id)
        return row if row and row.patient_id == patient_id else None

    def delete(self, upload_id) -> None:
        self.rows.pop(upload_id, None)


class World:
    def __init__(self, hapi: FakeHapi, index: FakeIndex, uploads: FakeUploads, files_root) -> None:
        self.hapi, self.index, self.uploads, self.files_root = hapi, index, uploads, files_root

    def files(self) -> list[str]:
        return sorted(p.relative_to(self.files_root).as_posix() for p in self.files_root.rglob("*") if p.is_file())


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Iterator[World]:
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    hapi, index, uploads = FakeHapi(), FakeIndex(), FakeUploads()
    client = HapiFhirClient(ENV["FHIR_SERVER_URL"], transport=httpx.MockTransport(hapi))
    monkeypatch.setattr(wiring, "api_hapi_client", lambda: client)
    monkeypatch.setattr(wiring, "api_upload_hapi_client", lambda: client)
    monkeypatch.setattr(wiring, "chunk_store", lambda settings: index)
    monkeypatch.setattr(wiring, "api_embedding_backend", lambda settings: index)
    monkeypatch.setattr(wiring, "api_uploads_store", lambda settings: uploads)
    monkeypatch.setattr(wiring, "api_upload_files", lambda: LocalUploadFiles(tmp_path))
    yield World(hapi, index, uploads, tmp_path)


def signed_in(patient_id: str = ME) -> TestClient:
    return TestClient(app, headers={"X-MAP-Session": sessions.issue("patient", patient_id)[0]})


def post(client: TestClient, body: object, content_type: str = "application/fhir+json",
         file_name: str = "export.json") -> httpx.Response:
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return client.post("/api/v1/me/documents", params={"file_name": file_name}, content=data,
                       headers={"Content-Type": content_type})


# ---------- upload ----------

def test_an_upload_loads_the_records_under_new_ids_for_the_signed_in_patient(world: World) -> None:
    response = post(signed_in(), bundle_of_another_system())

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "loaded" and body["file_name"] == "export.json"
    assert body["loaded"] == {"Encounter": 1, "Condition": 1}
    assert body["skipped"] == {"Patient": 1, "Claim": 1}
    [condition] = world.hapi.of_type("Condition")
    [encounter] = world.hapi.of_type("Encounter")
    assert condition["subject"] == {"reference": f"Patient/{ME}"}
    assert condition["encounter"] == {"reference": f"Encounter/{encounter['id']}"}
    assert {"system": UPLOAD_TAG_SYSTEM, "code": body["upload_id"]} in condition["meta"]["tag"]
    assert world.hapi.of_type("Claim") == [] and "Patient/p-77" not in world.hapi.resources


def test_an_upload_is_indexed_at_once_and_ends_no_records_yet(world: World) -> None:
    assert patients.has_records(ME) is False

    post(signed_in(), bundle_of_another_system())

    assert any(SECRET_TEXT in text for text in world.index.texts(ME))   # the chat's search finds it
    assert patients.has_records(ME) is True


def test_the_original_file_is_kept_and_the_upload_listed(world: World) -> None:
    upload_id = post(signed_in(), bundle_of_another_system(), file_name="my export (1).json").json()["upload_id"]

    listed = signed_in().get("/api/v1/me/documents").json()

    assert world.files() == [f"patients/{ME}/{upload_id}/my_export_1_.json"]
    assert [(u["upload_id"], u["file_name"], u["status"], u["resources"]) for u in listed] == [
        (upload_id, "my_export_1_.json", "loaded", 2)]
    assert signed_in(OTHER).get("/api/v1/me/documents").json() == []


def test_one_resource_without_a_bundle_can_be_uploaded(world: World) -> None:
    observation = {"resourceType": "Observation", "status": "final", "code": {"text": "Weight"},
                   "effectiveDateTime": "2024-03-01", "valueQuantity": {"value": 70, "unit": "kg"}}

    response = post(signed_in(), observation, content_type="application/json")

    assert response.status_code == 201
    [stored] = world.hapi.of_type("Observation")
    assert stored["subject"] == {"reference": f"Patient/{ME}"}


@pytest.mark.parametrize(("body", "content_type", "status"), [
    (b"hello", "text/plain", 415),
    (b"{}", "application/xml", 415),
    (b"not json", "application/json", 422),
    ({"no": "resourceType"}, "application/json", 422),
    ({"resourceType": "Condition", "subject": {"reference": f"Patient/{OTHER}"}}, "application/fhir+json", 422),
])
def test_a_bad_file_is_refused_and_loads_nothing(world: World, body: object, content_type: str, status: int) -> None:
    response = post(signed_in(), body, content_type=content_type)

    assert response.status_code == status
    assert set(response.json()) == {"detail", "error_class", "trace_id"}
    assert response.json()["error_class"] == "upload_rejected"
    assert world.hapi.transactions == [] and world.uploads.rows == {} and world.files() == []


def test_a_file_over_10_mb_is_refused_with_413(world: World) -> None:
    big = b'{"resourceType": "Bundle", "x": "' + b"a" * (10 * 1024 * 1024) + b'"}'

    response = post(signed_in(), big)

    assert response.status_code == 413
    assert world.hapi.transactions == []


def test_a_refusal_by_hapi_loads_nothing_and_is_listed_as_failed(world: World) -> None:
    world.hapi.refuse_with = 400

    response = post(signed_in(), bundle_of_another_system())

    assert response.status_code == 422
    assert "refused" in response.json()["detail"]
    assert [r.status for r in world.uploads.rows.values()] == ["failed"]
    assert world.hapi.of_type("Condition") == [] and world.files() == []


def test_uploads_need_a_session(world: World) -> None:
    response = TestClient(app).post("/api/v1/me/documents", content=b"{}",
                                    headers={"Content-Type": "application/json"})

    assert response.status_code == 401


def test_logs_of_an_upload_hold_no_record_content_and_no_file_name(world: World, caplog) -> None:
    caplog.set_level(logging.DEBUG)

    response = post(signed_in(), bundle_of_another_system(), file_name="Ann_Doe_records.json")

    assert response.status_code == 201
    # The app's own lines; the test client's httpx logger writes the URL it sent, which is the caller's
    server = [r for r in caplog.records if not r.name.startswith("httpx")]
    logged = "\n".join(f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in server)
    for secret in (SECRET_TEXT, "Dr. Lee", "Ann_Doe", "check-up"):
        assert secret not in logged
    assert "upload_loaded" in [getattr(r, "event", None) for r in server]


# ---------- delete ----------

def test_deleting_an_upload_removes_its_records_file_and_chunks(world: World) -> None:
    client = signed_in()
    upload_id = post(client, bundle_of_another_system()).json()["upload_id"]

    response = client.delete(f"/api/v1/me/documents/{upload_id}")

    assert response.status_code == 204
    assert world.hapi.of_type("Condition") == [] and world.hapi.of_type("Encounter") == []
    assert f"Patient/{ME}" in world.hapi.resources   # the patient stays
    assert not any(SECRET_TEXT in text for text in world.index.texts(ME))
    assert world.files() == [] and client.get("/api/v1/me/documents").json() == []
    assert patients.has_records(ME) is False


def test_deleting_one_upload_keeps_the_others(world: World) -> None:
    client = signed_in()
    first = post(client, bundle_of_another_system()).json()["upload_id"]
    post(client, bundle_of_another_system())

    client.delete(f"/api/v1/me/documents/{first}")

    assert len(world.hapi.of_type("Condition")) == 1
    assert sum(SECRET_TEXT in text for text in world.index.texts(ME)) == 1


@pytest.mark.parametrize("upload_id", ["not-a-uuid", "00000000-0000-0000-0000-000000000000"])
def test_deleting_an_unknown_upload_is_404(world: World, upload_id: str) -> None:
    assert signed_in().delete(f"/api/v1/me/documents/{upload_id}").status_code == 404


def test_another_patients_upload_cannot_be_deleted(world: World) -> None:
    upload_id = post(signed_in(), bundle_of_another_system()).json()["upload_id"]

    response = signed_in(OTHER).delete(f"/api/v1/me/documents/{upload_id}")

    assert response.status_code == 404
    assert len(world.hapi.of_type("Condition")) == 1


# ---------- re-indexing ----------

def test_reindexing_an_unchanged_record_embeds_nothing(world: World) -> None:
    post(signed_in(), bundle_of_another_system())
    world.index.embedded.clear()

    report = reindex_patient(ME)

    assert world.index.embedded == []
    assert (report.added, report.changed, report.removed) == (0, 0, 0)
    assert report.unchanged == len(world.index.texts(ME))
