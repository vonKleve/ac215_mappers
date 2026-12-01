"""application/patients.py: the sign-up Patient, its chunk, and the "no records yet" check.

HAPI is an httpx.MockTransport; the index (embedder and chunk store) is a recording fake.
"""
import json
import uuid
from collections.abc import Callable
from datetime import date

import httpx
import psycopg
import pytest

from adapters.fhir.hapi_client import HapiFhirClient
from application import patients, records, wiring
from domains.retrieval.chunks import Chunk
from domains.retrieval.errors import DatabaseUnavailableError
from ingestion.chunker import process_bundle

BASE = "http://hapi:8080/fhir"
ENV = {
    "DATABASE_URL": "postgresql://ehr_app:password@db.test:5432/ehr_db",
    "EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2", "MODEL_CACHE_DIR": "/models",
    "RAG_DATASET_ID": "demo-ds", "RAG_INDEX_VERSION": "unrecorded", "RAG_EMBEDDING_REVISION": "unrecorded",
    "RAG_EMBEDDING_DIMENSION": "384", "RAG_TOP_K": "5", "RAG_MIN_SCORE": "0.0", "RAG_CONTEXT_CHAR_BUDGET": "20000",
}

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def hapi(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], list[httpx.Request]]:
    """Make patients.py talk to `handler` instead of HAPI; returns the requests it receives."""
    def install(handler: Handler) -> list[httpx.Request]:
        received: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            received.append(request)
            return handler(request)

        client = HapiFhirClient(BASE, transport=httpx.MockTransport(record))
        monkeypatch.setattr(wiring, "api_hapi_client", lambda: client)
        return received
    return install


class FakeIndex:
    """The embedding backend and the chunk store, as index_patient uses them."""

    def __init__(self) -> None:
        self.stored: list = []
        self.embedded: list[str] = []
        self.fail_with: Exception | None = None

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.embedded += texts
        return [[1.0, 0.0] for _ in texts]

    def upsert(self, chunks: list, vectors: list) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.stored += chunks


@pytest.fixture
def index(monkeypatch: pytest.MonkeyPatch) -> FakeIndex:
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    fake = FakeIndex()
    monkeypatch.setattr(wiring, "api_embedding_backend", lambda settings: fake)
    monkeypatch.setattr(wiring, "chunk_store", lambda settings: fake)
    return fake


def echo_put(request: httpx.Request) -> httpx.Response:
    """HAPI's answer to a PUT: the resource it stored."""
    assert request.method == "PUT"
    return httpx.Response(201, json=json.loads(request.content))


PASSWORD = "a-long-enough-password"


def create() -> tuple[str, str]:
    return patients.create_patient("Ada", "Lovelace", date(1990, 12, 10), "female", PASSWORD)


# ---------- the Patient resource ----------

def test_the_patient_resource_has_the_sign_up_tag_and_the_given_details() -> None:
    resource = patients.new_patient_resource("id-1", "Ada", "Lovelace", date(1990, 12, 10), "female")

    assert resource["resourceType"] == "Patient"
    assert resource["id"] == "id-1"
    assert resource["meta"]["tag"] == [patients.SIGN_UP_TAG]
    assert resource["name"][0]["given"] == ["Ada"] and resource["name"][0]["family"] == "Lovelace"
    assert resource["birthDate"] == "1990-12-10" and resource["gender"] == "female"
    assert patients.is_sign_up(resource)


def test_synthea_patients_are_not_sign_up_patients() -> None:
    assert not patients.is_sign_up({"resourceType": "Patient", "id": "x"})
    assert not patients.is_sign_up({"resourceType": "Patient", "meta": {"tag": [{"system": "other", "code": "sign-up"}]}})


def test_the_patient_chunk_is_the_one_the_ingestion_chunker_writes(tmp_path) -> None:
    resource = patients.new_patient_resource("id-1", "Ada", "Lovelace", date(1990, 12, 10), "female")
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps({"resourceType": "Bundle", "entry": [{"resource": resource}]}), encoding="utf-8")

    from_ingestion = process_bundle(path)[0]
    item = patients.patient_chunk(resource, "demo-ds")

    assert item == Chunk(**from_ingestion, dataset="demo-ds")
    assert item.text == "Patient: Ada Lovelace, gender female, born 1990-12-10"


# ---------- create_patient ----------

def test_create_puts_the_patient_under_a_random_uuid(hapi, index: FakeIndex) -> None:
    received = hapi(echo_put)

    patient_id, label = create()

    assert uuid.UUID(patient_id).version == 4
    assert [(r.method, r.url.path) for r in received] == [("PUT", f"/fhir/Patient/{patient_id}")]
    sent = json.loads(received[0].content)
    assert sent["id"] == patient_id and patients.is_sign_up(sent)
    assert label == "Ada Lovelace, gender female, born 1990-12-10"
    assert records.FHIR_ID.fullmatch(patient_id)   # so login accepts it


def test_create_stores_the_hash_of_the_password_under_the_new_id(hapi, index: FakeIndex,
                                                                 passwords_store) -> None:
    hapi(echo_put)

    patient_id, _ = create()

    assert list(passwords_store.hashes) == [patient_id]
    assert passwords_store.hashes[patient_id].startswith("$argon2id$")
    assert PASSWORD not in passwords_store.hashes[patient_id]


def test_the_password_is_stored_before_hapi_is_called(hapi, index: FakeIndex, passwords_store) -> None:
    seen: list[int] = []
    hapi(lambda request: (seen.append(len(passwords_store.hashes)), echo_put(request))[1])

    create()

    assert seen == [1]


def test_a_failed_put_keeps_the_hash(hapi, index: FakeIndex, passwords_store) -> None:
    # A timeout can come after HAPI stored the patient: the hash must still guard it
    hapi(lambda request: httpx.Response(500, json={}))

    with pytest.raises(records.RecordsUnavailableError):
        create()
    assert len(passwords_store.hashes) == 1


def test_a_database_failure_stops_the_sign_up_before_hapi(hapi, index: FakeIndex, passwords_store,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    received = hapi(echo_put)

    def broken(patient_id: str, password_hash: str) -> None:
        raise psycopg.OperationalError("connection refused")
    monkeypatch.setattr(passwords_store, "add", broken)

    with pytest.raises(DatabaseUnavailableError):
        create()
    assert received == []


def test_two_sign_ups_get_different_ids(hapi, index: FakeIndex) -> None:
    hapi(echo_put)

    assert create()[0] != create()[0]


def test_create_indexes_the_patient_chunk_in_the_search_dataset(hapi, index: FakeIndex) -> None:
    hapi(echo_put)

    patient_id, _ = create()

    assert [(c.id, c.patient_id, c.resource_type, c.dataset) for c in index.stored] == [
        (patient_id, patient_id, "Patient", "demo-ds")]
    # Embedded as a document, like ingestion does: no query instruction in front
    assert index.embedded == ["Patient: Ada Lovelace, gender female, born 1990-12-10"]


def test_a_failed_index_write_does_not_fail_the_sign_up(hapi, index: FakeIndex, caplog) -> None:
    hapi(echo_put)
    index.fail_with = psycopg.OperationalError("connection refused")

    patient_id, _ = create()

    assert patient_id
    failures = [r for r in caplog.records if getattr(r, "event", None) == "tool_failed"]
    assert [r.fields["error_class"] for r in failures] == ["postgres_unavailable"]


def test_a_refusal_by_hapi_is_a_rejection(hapi, index: FakeIndex) -> None:
    hapi(lambda request: httpx.Response(422, json={"resourceType": "OperationOutcome"}))

    with pytest.raises(patients.PatientRejectedError):
        create()
    assert index.stored == []


@pytest.mark.parametrize("answer", [
    lambda request: httpx.Response(500, json={}),
    lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused", request=request)),
])
def test_hapi_down_is_records_unavailable(hapi, index: FakeIndex, answer: Handler) -> None:
    hapi(answer)

    with pytest.raises(records.RecordsUnavailableError):
        create()
    assert index.stored == []


# ---------- has_records ----------

def sign_up_patient(patient_id: str = "new-1") -> dict:
    return patients.new_patient_resource(patient_id, "Ada", "Lovelace", date(1990, 12, 10), "female")


def everything(*resources: dict) -> dict:
    return {"resourceType": "Bundle", "type": "searchset", "entry": [{"resource": r} for r in resources]}


def test_a_new_sign_up_patient_has_no_records(hapi) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/fhir/Patient/new-1":
            return httpx.Response(200, json=sign_up_patient())
        assert request.url.path == "/fhir/Patient/new-1/$everything"
        return httpx.Response(200, json=everything(sign_up_patient()))
    hapi(answer)

    assert patients.has_records("new-1") is False


def test_a_sign_up_patient_with_an_upload_has_records(hapi) -> None:
    condition = {"resourceType": "Condition", "id": "c-1", "subject": {"reference": "Patient/new-1"}}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/fhir/Patient/new-1":
            return httpx.Response(200, json=sign_up_patient())
        return httpx.Response(200, json=everything(sign_up_patient(), condition))
    hapi(answer)

    assert patients.has_records("new-1") is True


def test_a_synthea_patient_costs_one_read(hapi) -> None:
    received = hapi(lambda request: httpx.Response(200, json={"resourceType": "Patient", "id": "s-1"}))

    assert patients.has_records("s-1") is True
    assert [r.url.path for r in received] == ["/fhir/Patient/s-1"]


def test_when_hapi_is_down_the_chat_still_tries(hapi) -> None:
    hapi(lambda request: httpx.Response(503, json={}))

    assert patients.has_records("new-1") is True
