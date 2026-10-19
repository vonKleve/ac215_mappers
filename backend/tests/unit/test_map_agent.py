"""The agent's tools are scoped to the patient the server chose, whatever the model asks for."""
import importlib
import asyncio
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from pydantic_ai.models.test import TestModel

from agent.map_agent import PatientContext, map_agent, query_patient_fhir, scoped_fhir_query
from domains.retrieval.models import EvidenceItem, QueryMetadata, RetrievalResult
# agent/__init__.py exports the Agent object under the module's own name, so get the module itself
map_agent_module = importlib.import_module("agent.map_agent")


def evidence(patient_id: str) -> RetrievalResult:
    item = EvidenceItem(
        evidence_id="ds:unrecorded:obs-1", patient_id=patient_id, resource_type="Observation",
        resource_id="obs-1", chunk_id="obs-1", text="laboratory on 2024-01-02: LDL = 120 mg/dL",
        source_reference="Observation/obs-1", similarity_score=0.8, dataset_id="ds",
        index_version="unrecorded", metadata={"source_references": ["Observation/obs-1"]},
    )
    metadata = QueryMetadata(patient_id=patient_id, retrieval_count=1, dataset_id="ds",
                             index_version="unrecorded", embedding_model_id="m", embedding_revision="r")
    return RetrievalResult(evidence=[item], query_metadata=metadata)


def test_fhir_query_replaces_any_patient_filter_with_the_bound_patient() -> None:
    query = scoped_fhir_query(
        "Observation",
        "patient=other&subject:Patient=other&patient.name=Smith&_has:Condition:patient:code=x"
        "&code=http://loinc.org|2093-3&_sort=date",
        "patient-a",
    )
    params = parse_qsl(query)
    assert ("patient", "patient-a") in params
    assert ("code", "http://loinc.org|2093-3") in params and ("_sort", "date") in params
    assert "other" not in query and "Smith" not in query and "_has" not in query
    assert ("_count", "50") in params


def test_fhir_query_for_patient_resource_uses_id_and_keeps_explicit_count() -> None:
    params = parse_qsl(scoped_fhir_query("Patient", "_id=other&_count=5", "patient-a"))
    assert params == [("_count", "5"), ("_id", "patient-a")]


def test_fhir_tool_sends_only_the_bound_patient(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[str] = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            requested.append(url)
            return SimpleNamespace(status_code=200, text='{"resourceType": "Bundle"}')

    monkeypatch.setenv("FHIR_SERVER_URL", "http://hapi:8080/fhir")
    monkeypatch.setattr(map_agent_module.httpx, "AsyncClient", FakeClient)
    ctx = SimpleNamespace(deps=PatientContext("patient-a"))

    result = asyncio.run(query_patient_fhir(ctx, "Observation", "patient=other&code=2093-3"))
    assert result == '{"resourceType": "Bundle"}'
    url = urlsplit(requested[0])
    assert url.path == "/fhir/Observation"
    assert ("patient", "patient-a") in parse_qsl(url.query) and "other" not in url.query

    # A resource type that isn't a plain FHIR type (e.g. a path to another record) is refused
    assert asyncio.run(query_patient_fhir(ctx, "Patient/other", "")).startswith("Error")
    assert len(requested) == 1


def test_search_tool_retrieves_for_the_bound_patient(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str | None]] = []

    def fake_retrieve(question: str, patient_id: str | None = None, top_k: int = 5) -> RetrievalResult:
        calls.append((question, patient_id))
        return evidence(patient_id or "")

    monkeypatch.setattr(map_agent_module, "retrieve_patient_records", fake_retrieve)
    with map_agent.override(model=TestModel(call_tools=["search_patient_records"])):
        result = map_agent.run_sync("How has my LDL changed?", deps=PatientContext("patient-a"))

    assert [patient for _, patient in calls] == ["patient-a"]
    assert "Observation/obs-1" in result.output
