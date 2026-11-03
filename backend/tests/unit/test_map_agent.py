"""The agent's tools are scoped to the patient the server chose, whatever the model asks for."""
import asyncio
import importlib
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from pydantic_ai.models.test import TestModel

from agent.map_agent import (
    PatientContext, map_agent, paging_note, query_patient_fhir, scoped_fhir_query, search_patient_records,
)
from domains.retrieval.errors import ConfigurationError, DatabaseUnavailableError, IndexCompatibilityError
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


def no_search(question: str, top_k: int) -> RetrievalResult:
    raise AssertionError("not expected to search")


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
    ctx = SimpleNamespace(deps=PatientContext("patient-a", search_records=no_search))

    result = asyncio.run(query_patient_fhir(ctx, "Observation", "patient=other&code=2093-3"))
    assert result == '{"resourceType": "Bundle"}'
    url = urlsplit(requested[0])
    assert url.path == "/fhir/Observation"
    assert ("patient", "patient-a") in parse_qsl(url.query) and "other" not in url.query

    # A resource type that isn't a plain FHIR type (e.g. a path to another record) is refused
    assert asyncio.run(query_patient_fhir(ctx, "Patient/other", "")).startswith("Error")
    assert len(requested) == 1


def test_search_tool_uses_the_search_bound_by_the_server() -> None:
    questions: list[str] = []

    def search_for_patient_a(question: str, top_k: int) -> RetrievalResult:
        questions.append(question)
        return evidence("patient-a")

    deps = PatientContext("patient-a", search_records=search_for_patient_a)
    with map_agent.override(model=TestModel(call_tools=["search_patient_records"])):
        result = map_agent.run_sync("How has my LDL changed?", deps=deps)

    assert len(questions) == 1
    assert "Observation/obs-1" in result.output


@pytest.mark.parametrize("error", [DatabaseUnavailableError("down"), IndexCompatibilityError("no dataset")])
def test_search_tool_points_to_fhir_when_the_index_is_unavailable(error: Exception) -> None:
    def failing_search(question: str, top_k: int) -> RetrievalResult:
        raise error

    ctx = SimpleNamespace(deps=PatientContext("patient-a", search_records=failing_search))
    result = search_patient_records(ctx, "How has my LDL changed?")
    assert "unavailable" in result and "query_patient_fhir" in result


def test_search_tool_lets_other_errors_fail() -> None:
    def misconfigured_search(question: str, top_k: int) -> RetrievalResult:
        raise ConfigurationError("bad embedding model")

    ctx = SimpleNamespace(deps=PatientContext("patient-a", search_records=misconfigured_search))
    with pytest.raises(ConfigurationError):
        search_patient_records(ctx, "How has my LDL changed?")


def test_search_tool_asks_to_check_fhir_before_saying_a_record_is_missing() -> None:
    def empty_search(question: str, top_k: int) -> RetrievalResult:
        return evidence("patient-a").model_copy(update={"evidence": []})

    ctx = SimpleNamespace(deps=PatientContext("patient-a", search_records=empty_search))
    result = search_patient_records(ctx, "Do I have asthma?")
    assert "found nothing" in result and "query_patient_fhir" in result


def test_paging_note_tells_the_model_a_result_is_partial() -> None:
    partial = '{"resourceType": "Bundle", "total": 100, "link": [{"relation": "next", "url": "x"}], "entry": [{}, {}]}'
    complete = '{"resourceType": "Bundle", "total": 2, "link": [{"relation": "self", "url": "x"}], "entry": [{}, {}]}'
    assert "only 2 of 100" in paging_note(partial) and "_sort=-date" in paging_note(partial)
    assert paging_note(complete) == ""
    assert paging_note("not json") == ""
