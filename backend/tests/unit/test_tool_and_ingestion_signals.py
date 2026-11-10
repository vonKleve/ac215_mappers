"""Events below the request: a patient filter that the model wrote, and the summary of an
ingestion run."""
import asyncio
import importlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.map_agent import PatientContext, query_patient_fhir
from application import ingest, telemetry
from application.settings import Settings
from ingestion.fhir_loader import LoadReport

map_agent_module = importlib.import_module("agent.map_agent")
PATIENT = "patient-a"


def events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict]:
    lines = [json.loads(telemetry.JsonFormatter().format(record)) for record in caplog.records]
    return [line for line in lines if line.get("event") == name]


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
    return asyncio.run(query_patient_fhir(ctx, "Observation", search_params))


def test_a_patient_filter_written_by_the_model_is_flagged_by_name_only(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    ok = fake_client(response=SimpleNamespace(status_code=200, text='{"resourceType": "Bundle"}'))
    with caplog.at_level(logging.WARNING):
        run_tool(monkeypatch, ok, search_params="patient=someone-else&code=2093-3")

    [flagged] = events(caplog, "foreign_patient_filter")
    assert flagged["parameters"] == ["patient"]
    assert "someone-else" not in json.dumps(flagged)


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
