"""A patient's visit through the real app, with only its outgoing connections mocked.

Everything between the HTTP request and the network is the app's own code: routes, sessions,
records.py, the HAPI client, the agent and its tools, the RAG engine and the index adapters.
Four things are mocked, where the app leaves the process:

- HAPI: an httpx.MockTransport behind both HTTP clients (records.py's and the FHIR tool's)
- Postgres: psycopg.connect, which answers the three queries a record search makes
- Gemini: a pydantic-ai FunctionModel that calls both tools, then answers
- the embedding model, which downloads on first use: a fixed vector
"""
import importlib
import json
from collections.abc import Iterator
from datetime import date
from typing import Self

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from adapters.fhir.hapi_client import HapiFhirClient
from adapters.store import chunk_store
from agent.map_agent import EVIDENCE_PER_SEARCH
from application import sessions, wiring
from conftest import DEMO_PASSWORD
from main import app

map_agent_module = importlib.import_module("agent.map_agent")

HAPI_URL = "http://hapi.test/fhir"
PATIENT, OTHER = "patient-a", "patient-b"
DATASET = "test-ds"
MODEL = "sentence-transformers/all-MiniLM-L6-v2"
ENV = {
    "SESSION_SECRET": "test-session-secret-of-at-least-32-chars",
    "FHIR_SERVER_URL": HAPI_URL,
    "DATABASE_URL": "postgresql://ehr_app:password@db.test:5432/ehr_db",
    "EMBEDDING_MODEL": MODEL, "MODEL_CACHE_DIR": "/models",
    "RAG_DATASET_ID": DATASET, "RAG_INDEX_VERSION": "unrecorded", "RAG_EMBEDDING_REVISION": "unrecorded",
    "RAG_EMBEDDING_DIMENSION": "384", "RAG_TOP_K": "5", "RAG_MIN_SCORE": "0.0", "RAG_CONTEXT_CHAR_BUDGET": "20000",
}
PATIENTS = {
    PATIENT: {"resourceType": "Patient", "id": PATIENT, "gender": "female", "birthDate": "1980-01-02",
              "name": [{"given": ["Ada"], "family": "Example"}]},
    OTHER: {"resourceType": "Patient", "id": OTHER, "gender": "male", "birthDate": "1975-05-06",
            "name": [{"given": ["Bob"], "family": "Example"}]},
}
LDL = {"resourceType": "Observation", "id": "obs-1", "status": "final", "code": {"text": "LDL cholesterol"},
       "subject": {"reference": f"Patient/{PATIENT}"}, "effectiveDateTime": "2024-01-02",
       "valueQuantity": {"value": 120, "unit": "mg/dL"}}
# A row of the vector search: the chunks columns, then the cosine distance
CHUNK_ROW = ("chunk-1", PATIENT, "Observation", date(2024, 1, 2), "laboratory on 2024-01-02: LDL = 120 mg/dL",
             ["obs-1"], DATASET, 0.2)
FOREIGN_ROW = ("chunk-9", OTHER, "Observation", date(2024, 1, 2), "OTHER-PATIENT-MARKER", ["obs-9"], DATASET, 0.1)


class FakeHapi:
    """HAPI's REST API as far as the app uses it. It keeps every request it gets."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.down = False
        self.patients = dict(PATIENTS)   # sign-up adds to it

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        path = request.url.path.removeprefix("/fhir/")
        if request.method == "PUT" and path.startswith("Patient/"):
            stored = json.loads(request.content)
            self.patients[path.removeprefix("Patient/")] = stored
            return httpx.Response(201, json=stored)
        if path == "Patient":
            return httpx.Response(200, json=bundle(list(self.patients.values())))
        if path.startswith("Patient/") and path.endswith("/$everything"):
            # Only the sign-up patients reach $everything; their record is the Patient alone
            return httpx.Response(200, json=bundle([self.patients[path.split("/")[1]]]))
        if path.startswith("Patient/"):
            patient = self.patients.get(path.removeprefix("Patient/"))
            return httpx.Response(200, json=patient) if patient else httpx.Response(404, json={})
        matches = [LDL] if path == "Observation" and request.url.params.get("patient") == PATIENT else []
        return httpx.Response(200, json=bundle(matches))

    def searches(self, resource_type: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == f"/fhir/{resource_type}"]


class FakeDatabase:
    """Postgres as a record search uses it: the dataset's row, the vector column's size, and the
    search. `rows` is what the search returns; every query is kept with its parameters."""

    def __init__(self) -> None:
        self.rows: list[tuple] = [CHUNK_ROW]
        self.queries: list[tuple[str, tuple]] = []
        self.down = False
        self.closed = False
        self.written: list[tuple] = []   # rows of INSERT INTO chunks

    def connect(self, url: str, **kwargs: object) -> FakeDatabase:
        if self.down:
            raise psycopg.OperationalError("connection refused")
        return self

    def execute(self, query: str, params: tuple | list = ()) -> Rows:
        self.queries.append((" ".join(query.split()), tuple(params)))
        if "to_regclass('chunk_datasets')" in query:
            return Rows([("chunk_datasets",)])
        if "FROM chunk_datasets" in query:
            return Rows([(params[0], MODEL, len(self.rows), "2026-11-01")])
        if "FROM pg_attribute" in query:
            return Rows([(384,)])
        if "FROM chunks WHERE patient_id" in query:
            return Rows(self.rows)
        raise AssertionError(f"unexpected query: {query}")

    def cursor(self) -> FakeDatabase:
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def executemany(self, query: str, rows: list[tuple]) -> None:
        assert "INSERT INTO chunks" in query
        self.written += [row[:-1] for row in rows]   # without the vector

    def searches(self) -> list[tuple]:
        """The parameters of each vector search, without the query vector."""
        return [params[1:] for query, params in self.queries if "FROM chunks WHERE patient_id" in query]

    def close(self) -> None:
        self.closed = True


class Rows(list):
    def fetchone(self) -> tuple | None:
        return self[0] if self else None

    def fetchall(self) -> list[tuple]:
        return list(self)


class FixedEmbedding:
    """The embedding backend's interface, without the model."""

    def __init__(self, model_name: str, dim: int, cache_dir: str | None = None) -> None:
        self.model_name, self.dim = model_name, dim

    def embed_query(self, text: str) -> list[float]:
        return [1.0] + [0.0] * (self.dim - 1)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]


class ScriptedGemini:
    """First turn: call both tools, with a patient filter of its own in the FHIR search.
    Second turn: answer. It keeps what the tools returned, which is what Gemini would see."""

    def __init__(self) -> None:
        self.tool_results: dict[str, str] = {}

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        returns = [part for message in messages for part in message.parts if isinstance(part, ToolReturnPart)]
        if not returns:
            return ModelResponse(parts=[
                ToolCallPart("search_patient_records", {"question": "LDL cholesterol"}),
                ToolCallPart("query_patient_fhir", {"resource_type": "Observation",
                                                    "search_params": f"code=2093-3&patient={OTHER}"}),
            ])
        self.tool_results = {part.tool_name: str(part.content) for part in returns}
        return ModelResponse(parts=[TextPart("Your LDL was 120 mg/dL [Observation/obs-1].")])


@pytest.fixture
def hapi(monkeypatch: pytest.MonkeyPatch) -> FakeHapi:
    fake = FakeHapi()
    transport = httpx.MockTransport(fake)
    monkeypatch.setattr(wiring, "api_hapi_client", lambda: HapiFhirClient(HAPI_URL, transport=transport))

    class MockedAsyncClient(httpx.AsyncClient):   # the FHIR tool opens its own client
        def __init__(self, **kwargs: object) -> None:
            super().__init__(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", MockedAsyncClient)
    return fake


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeDatabase]:
    fake = FakeDatabase()
    monkeypatch.setattr(chunk_store.psycopg, "connect", fake.connect)
    monkeypatch.setattr(chunk_store, "register_vector", lambda connection: None)
    monkeypatch.setattr(wiring, "LazyFastEmbedBackend", FixedEmbedding)
    # The engine and its store are built once per process: build them on the fakes, then drop them
    wiring.build_rag_engine.cache_clear()
    wiring._pg_store.cache_clear()
    wiring._embedding_backend.cache_clear()
    yield fake
    wiring.build_rag_engine.cache_clear()
    wiring._pg_store.cache_clear()
    wiring._embedding_backend.cache_clear()


@pytest.fixture
def gemini(monkeypatch: pytest.MonkeyPatch) -> ScriptedGemini:
    script = ScriptedGemini()
    monkeypatch.setattr(map_agent_module.map_agent, "model", FunctionModel(script))
    return script


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)


def bundle(resources: list[dict]) -> dict:
    return {"resourceType": "Bundle", "type": "searchset", "entry": [{"resource": r} for r in resources]}


def signed_in(role: str = "patient") -> TestClient:
    return TestClient(app, headers={"X-MAP-Session": sessions.issue(role, PATIENT)[0]})


def test_a_patient_logs_in_and_pages_through_their_records(hapi: FakeHapi) -> None:
    client = TestClient(app)

    patients = signed_in("admin").get("/api/v1/auth/patients").json()
    login = client.post("/api/v1/auth/login", json={"role": "patient", "patient_id": PATIENT,
                                                    "password": DEMO_PASSWORD})
    page = client.get("/api/v1/me/records/Observation", params={"offset": 50},
                      headers={"X-MAP-Session": login.json()["token"]})

    assert [p["patient_id"] for p in patients] == [PATIENT, OTHER]   # by label: Ada, then Bob
    assert login.status_code == 200 and login.json()["label"].startswith("Ada Example")
    [search] = hapi.searches("Observation")
    assert dict(search.url.params) == {"patient": PATIENT, "_sort": "-date,_id", "_count": "50", "_offset": "50"}
    assert page.json()["records"] == [{"id": "Observation/obs-1", "date": "2024-01-02",
                                       "text": page.json()["records"][0]["text"]}]
    assert "LDL" in page.json()["records"][0]["text"]


def test_a_question_reaches_both_tools_for_the_session_patient_only(
        hapi: FakeHapi, database: FakeDatabase, gemini: ScriptedGemini) -> None:
    response = signed_in().post("/api/v1/me/ask", json={
        "messages": [{"role": "user", "content": "What was my last LDL?"}]})

    assert response.status_code == 200
    assert response.json() == {"response": "Your LDL was 120 mg/dL [Observation/obs-1]."}
    # The record index: searched for this patient in this dataset only, 8 results at most
    assert database.searches() == [(PATIENT, DATASET, EVIDENCE_PER_SEARCH)]
    assert "LDL = 120 mg/dL" in gemini.tool_results["search_patient_records"]
    # HAPI: the model's own patient filter was replaced by the session's
    [search] = hapi.searches("Observation")
    assert search.url.params.get_list("patient") == [PATIENT]
    assert search.url.params["code"] == "2093-3"
    assert '"obs-1"' in gemini.tool_results["query_patient_fhir"]


def test_a_search_row_of_another_patient_never_reaches_the_model(
        hapi: FakeHapi, database: FakeDatabase, gemini: ScriptedGemini) -> None:
    database.rows = [CHUNK_ROW, FOREIGN_ROW]   # as if the WHERE clause failed

    response = signed_in().post("/api/v1/me/ask", json={
        "messages": [{"role": "user", "content": "What was my last LDL?"}]})

    assert response.status_code == 200   # the agent goes on with HAPI
    assert "OTHER-PATIENT-MARKER" not in str(gemini.tool_results)
    assert "unavailable" in gemini.tool_results["search_patient_records"]


def test_an_admin_search_asks_the_database_for_the_patient_in_the_body(database: FakeDatabase) -> None:
    database.rows = [FOREIGN_ROW]

    response = signed_in("admin").post("/api/v1/rag/search", json={"prompt": "LDL", "patient_id": OTHER})

    assert response.status_code == 200
    assert database.searches() == [(OTHER, DATASET, 5)]
    assert [item["source_reference"] for item in response.json()["evidence"]] == ["Observation/obs-9"]


def test_hapi_down_is_a_classified_503(hapi: FakeHapi) -> None:
    hapi.down = True

    response = signed_in("admin").get("/api/v1/auth/patients")

    assert response.status_code == 503
    assert response.json()["error_class"] == "hapi_unavailable"
    assert "connection refused" not in response.text


def test_postgres_down_is_a_classified_503(database: FakeDatabase) -> None:
    database.down = True

    response = signed_in("admin").post("/api/v1/rag/search", json={"prompt": "LDL", "patient_id": PATIENT})

    assert response.status_code == 503
    assert response.json()["error_class"] == "postgres_unavailable"
    assert "password" not in response.text


def test_a_visitor_signs_up_logs_in_and_hears_there_are_no_records_yet(
        hapi: FakeHapi, database: FakeDatabase, gemini: ScriptedGemini) -> None:
    client = TestClient(app)

    created = client.post("/api/v1/patients", json={
        "given": "Grace", "family": "Hopper", "birth_date": "1986-12-09", "gender": "female",
        "password": "grace-hopper-password"})
    patient_id = created.json()["patient_id"]
    login = client.post("/api/v1/auth/login", json={"role": "patient", "patient_id": patient_id,
                                                    "password": "grace-hopper-password"})
    answer = client.post("/api/v1/me/ask", headers={"X-MAP-Session": login.json()["token"]},
                         json={"messages": [{"role": "user", "content": "What was my last LDL?"}]})
    admin_list = signed_in("admin").get("/api/v1/auth/patients").json()

    assert created.status_code == 201 and login.status_code == 200
    assert login.json()["label"] == "Grace Hopper, gender female, born 1986-12-09"
    # HAPI holds the new Patient, tagged; the index holds its chunk in the search dataset
    assert hapi.patients[patient_id]["meta"]["tag"][0]["code"] == "sign-up"
    assert [row[0] for row in database.written] == [patient_id]
    assert database.written[0][6] == DATASET
    # The chat answers without the model, and the admin sees the new patient
    assert answer.status_code == 200 and "no records" in answer.json()["response"]
    assert gemini.tool_results == {}
    assert patient_id in [p["patient_id"] for p in admin_list]
