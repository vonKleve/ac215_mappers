"""Spans and events below the request: the steps of a record search, the FHIR tool's failures,
and the summary of an ingestion run."""
import asyncio
import importlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent.map_agent import PatientContext, query_patient_fhir
from application import ingest, telemetry
from application.settings import Settings
from domains.retrieval.context import ContextBuilder
from domains.retrieval.models import RetrievalRequest
from domains.retrieval.service import RAGEngine
from ingestion.fhir_loader import LoadReport
from test_rag_engine import RecordingAnswerer, RecordingEmbedder, RecordingStore, evidence_item

map_agent_module = importlib.import_module("agent.map_agent")
PATIENT = "patient-a"


def events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict]:
    lines = [json.loads(telemetry.JsonFormatter().format(record)) for record in caplog.records]
    return [line for line in lines if line.get("event") == name]


# ---------- the steps of a record search ----------

def test_a_search_has_one_span_per_step_and_counts_what_the_budget_removed(spans: InMemorySpanExporter) -> None:
    short = evidence_item()
    long = evidence_item().model_copy(update={"chunk_id": "chunk-2", "evidence_id": "evidence-2",
                                              "text": "x" * 200})
    engine = RAGEngine(embedder=RecordingEmbedder(), store=RecordingStore(evidence=[short, long]),
                       context_builder=ContextBuilder(100), answerer=RecordingAnswerer(),
                       dataset_id="test-ds", index_version="v0", default_top_k=5, min_score=0.0)

    result = engine.retrieve(RetrievalRequest(prompt="blood pressure", patient_id=PATIENT, top_k=5))

    assert len(result.evidence) == 1
    by_name = {span.name: span for span in spans.get_finished_spans()}
    assert {"read index metadata", "embed query", "vector search", "build context"} <= set(by_name)
    assert by_name["vector search"].attributes["map.search.results"] == 2
    assert by_name["build context"].attributes["map.context.results_removed"] == 1


# ---------- the FHIR tool ----------

def fake_client(*, response: SimpleNamespace | None = None, error: Exception | None = None) -> type:
    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            if error is not None:
                raise error
            return response

    return FakeClient


def run_tool(monkeypatch: pytest.MonkeyPatch, client: type, search_params: str = "code=2093-3") -> str:
    monkeypatch.setenv("FHIR_SERVER_URL", "http://hapi:8080/fhir")
    monkeypatch.setattr(map_agent_module.httpx, "AsyncClient", client)
    ctx = SimpleNamespace(deps=PatientContext(PATIENT, search_records=lambda *args: None))
    # pydantic-ai runs each tool inside its own span; stand in for it
    with trace.get_tracer("test").start_as_current_span("execute_tool query_patient_fhir"):
        return asyncio.run(query_patient_fhir(ctx, "Observation", search_params))


@pytest.mark.parametrize(("client", "error_class"), [
    (fake_client(error=httpx.ConnectTimeout("timed out")), "hapi_unavailable"),
    (fake_client(response=SimpleNamespace(status_code=503, text="busy")), "hapi_unavailable"),
    (fake_client(response=SimpleNamespace(status_code=400, text="Unknown search parameter")), "hapi_rejected"),
])
def test_a_failed_fhir_search_is_a_tool_failure_with_its_class(
        monkeypatch: pytest.MonkeyPatch, spans: InMemorySpanExporter, caplog: pytest.LogCaptureFixture,
        client: type, error_class: str) -> None:
    with caplog.at_level(logging.WARNING):
        run_tool(monkeypatch, client)

    [failed] = events(caplog, "tool_failed")
    assert failed["error_class"] == error_class and failed["failure_level"] == "tool"
    by_name = {span.name: span for span in spans.get_finished_spans()}
    assert by_name["execute_tool query_patient_fhir"].attributes["map.error_class"] == error_class
    assert by_name["HAPI request"].status.status_code is trace.StatusCode.ERROR


def test_the_hapi_span_names_the_resource_type_but_not_the_url(monkeypatch: pytest.MonkeyPatch,
                                                               spans: InMemorySpanExporter) -> None:
    page = json.dumps({"resourceType": "Bundle", "total": 120, "entry": [{}] * 50,
                       "link": [{"relation": "next", "url": "http://hapi/fhir?page=2"}]})
    run_tool(monkeypatch, fake_client(response=SimpleNamespace(status_code=200, text=page)))

    by_name = {span.name: span for span in spans.get_finished_spans()}
    hapi = by_name["HAPI request"]
    assert hapi.attributes["fhir.resource_type"] == "Observation"
    assert hapi.attributes["http.response.status_code"] == 200
    assert PATIENT not in json.dumps(dict(hapi.attributes), default=str)
    tool = by_name["execute_tool query_patient_fhir"]
    assert tool.attributes["map.fhir.partial"] is True and tool.attributes["map.fhir.truncated"] is False


def test_a_patient_filter_written_by_the_model_is_flagged_by_name_only(
        monkeypatch: pytest.MonkeyPatch, spans: InMemorySpanExporter, caplog: pytest.LogCaptureFixture) -> None:
    ok = fake_client(response=SimpleNamespace(status_code=200, text='{"resourceType": "Bundle"}'))
    with caplog.at_level(logging.WARNING):
        run_tool(monkeypatch, ok, search_params="patient=someone-else&code=2093-3")

    [flagged] = events(caplog, "foreign_patient_filter")
    assert flagged["parameters"] == ["patient"]
    assert "someone-else" not in json.dumps(flagged)
    tool = next(span for span in spans.get_finished_spans() if span.name.startswith("execute_tool"))
    assert tool.attributes["map.fhir.patient_filter_replaced"] is True


# ---------- the ingestion summary ----------

@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(database_url="postgresql://x", hapi_url="http://hapi", embedding_model="m",
                    model_cache_dir=tmp_path, data_dir=tmp_path)


def test_an_ingestion_run_logs_one_summary_with_counts_only(
        monkeypatch: pytest.MonkeyPatch, settings: Settings, tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    chunks = tmp_path / "chunks.jsonl"
    chunks.write_text('{"id": 1}\n{"id": 2}\n{"id": 3}\n')
    report = LoadReport(loaded=["Ann_Lee_1.json", "Bo_Ray_2.json"], skipped=[],
                        failed={"Jane_Doe_3.json": "HTTP 500"})
    monkeypatch.setattr(ingest, "_load", lambda *args, **kwargs: report)
    monkeypatch.setattr(ingest, "chunk", lambda *args, **kwargs: chunks)
    monkeypatch.setattr(ingest, "index", lambda *args, **kwargs: 3)

    with caplog.at_level(logging.INFO):
        failed = ingest.ingest_dataset(settings, tmp_path, "demo")

    assert failed == {"Jane_Doe_3.json"}
    [summary] = events(caplog, "ingestion_finished")
    assert summary["outcome"] == "partial" and summary["severity"] == "WARNING"
    assert (summary["bundles_loaded"], summary["bundles_failed"], summary["chunks_written"],
            summary["chunks_embedded"]) == (2, 1, 3, 3)
    assert not any(name in json.dumps(summary) for name in ("Ann_Lee", "Bo_Ray", "Jane_Doe"))


def test_a_failed_ingestion_run_is_logged_before_the_error_goes_on(
        monkeypatch: pytest.MonkeyPatch, settings: Settings, tmp_path: Path,
        caplog: pytest.LogCaptureFixture) -> None:
    def hapi_down(*args, **kwargs):
        raise TimeoutError("FHIR server at http://hapi not ready after 300s")

    monkeypatch.setattr(ingest, "_load", hapi_down)
    with caplog.at_level(logging.INFO), pytest.raises(TimeoutError):
        ingest.ingest_dataset(settings, tmp_path, "demo")

    [summary] = events(caplog, "ingestion_finished")
    assert summary["outcome"] == "failed" and summary["error_type"] == "TimeoutError"
