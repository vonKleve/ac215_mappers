"""python -m cli.ingest on the ingestion fixture, with HAPI, the vector store and the embedding
model faked (ingestion_fixture): each command's exit code and what it leaves behind."""
import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from application import telemetry, wiring
from cli.ingest import LOAD_FAILED, main
from ingestion_fixture import FIXTURE_DIR, ROSA, TOM, FakeEmbedder, FakeHapi, InMemoryChunkStore

UNKNOWN = "dddddddd-1111-2222-3333-444444444444"


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """The settings the job reads, and fakes in place of what application/wiring.py builds."""
    data = tmp_path / "data"
    for name, value in {"DATABASE_URL": "postgresql://fake", "FHIR_SERVER_URL": "http://hapi.fake/fhir",
                        "EMBEDDING_MODEL": "fake-embedder", "MODEL_CACHE_DIR": str(tmp_path / "models"),
                        "DATA_DIR": str(data)}.items():
        monkeypatch.setenv(name, value)
    fakes = SimpleNamespace(hapi=FakeHapi(), store=InMemoryChunkStore(), embedder=FakeEmbedder(), data=data)
    monkeypatch.setattr(wiring, "hapi_client", lambda settings: fakes.hapi)
    monkeypatch.setattr(wiring, "chunk_store", lambda settings: fakes.store)
    monkeypatch.setattr(wiring, "document_embedder", lambda settings: fakes.embedder)
    # The job's JSON logging would replace the root logger's handlers, pytest's included
    monkeypatch.setattr(telemetry, "configure_logging", lambda *args, **kwargs: None)
    monkeypatch.setattr(telemetry, "log_service_started", lambda *args, **kwargs: None)
    return fakes


def run_all(*args: str) -> int:
    return main(["all", "--fhir-dir", str(FIXTURE_DIR), "--dataset", "fixture", *args])


def chunk_file_lines(services: SimpleNamespace) -> int:
    path = services.data / "processed" / "fixture" / "chunks.jsonl"
    return len(path.read_text(encoding="utf-8").splitlines())


def test_all_loads_chunks_and_indexes_the_fixture(services: SimpleNamespace) -> None:
    assert run_all() == 0

    assert {("Patient", ROSA), ("Patient", TOM)} <= services.hapi.records.keys()
    stored = services.store.chunks("fixture")
    assert len(stored) == chunk_file_lines(services)
    assert {c.patient_id for c in stored} == {ROSA, TOM}
    assert (services.data / "processed" / "fixture" / "manifest.json").exists()


def test_a_second_run_changes_nothing(services: SimpleNamespace) -> None:
    run_all()
    records, rows, batches = copy.deepcopy(services.hapi.records), dict(services.store.rows), len(services.embedder.batches)

    assert run_all() == 0

    assert services.hapi.records == records
    assert services.store.rows == rows
    assert len(services.embedder.batches) == batches


def test_patients_picks_whose_records_are_loaded_and_indexed(services: SimpleNamespace) -> None:
    assert run_all("--patients", TOM) == 0

    assert ("Patient", ROSA) not in services.hapi.records
    assert {c.patient_id for c in services.store.chunks("fixture")} == {TOM}


def test_an_unknown_patient_fails_before_anything_loads(services: SimpleNamespace,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    assert run_all("--patients", TOM, UNKNOWN) == 1

    assert UNKNOWN in capsys.readouterr().out
    assert services.hapi.ready_checks == 0 and services.hapi.transactions == []
    assert services.store.rows == {}
    assert not (services.data / "processed" / "fixture").exists()


def test_a_patient_hapi_refuses_is_left_out_of_the_index(services: SimpleNamespace,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    # So every chunk MAP can cite opens a record in HAPI
    services.hapi.refuse_patients.add(ROSA)

    assert run_all() == 1

    assert LOAD_FAILED in capsys.readouterr().out
    assert {c.patient_id for c in services.store.chunks("fixture")} == {TOM}


def test_the_steps_one_at_a_time_give_the_same_index(services: SimpleNamespace) -> None:
    assert main(["load-hapi", "--fhir-dir", str(FIXTURE_DIR)]) == 0
    assert main(["chunk", "--fhir-dir", str(FIXTURE_DIR), "--dataset", "fixture"]) == 0
    assert main(["index", "--dataset", "fixture"]) == 0

    assert ("Patient", ROSA) in services.hapi.records
    assert len(services.store.chunks("fixture")) == chunk_file_lines(services)


def test_load_hapi_exits_1_when_a_bundle_is_refused(services: SimpleNamespace,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    services.hapi.refuse_patients.add(TOM)

    assert main(["load-hapi", "--fhir-dir", str(FIXTURE_DIR)]) == 1

    assert LOAD_FAILED in capsys.readouterr().out


def test_index_before_chunk_says_to_chunk_first(services: SimpleNamespace,
                                                capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["index", "--dataset", "fixture"]) == 1

    assert "run the 'chunk' command first" in capsys.readouterr().out
    assert services.store.rows == {}


def test_stats_lists_each_dataset_with_its_model_and_counts(services: SimpleNamespace,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["stats"]) == 0
    assert "The vector store is empty." in capsys.readouterr().out
    run_all()
    capsys.readouterr()

    assert main(["stats"]) == 0

    out = capsys.readouterr().out
    assert f"fixture: {chunk_file_lines(services)} chunks, fake-embedder, indexed 2026-12-11" in out
    assert "ObservationSeries" in out


def test_search_prints_one_patients_top_chunks(services: SimpleNamespace,
                                               capsys: pytest.CaptureFixture[str]) -> None:
    run_all()
    capsys.readouterr()

    assert main(["search", "what is my latest a1c", "--patient", "rosa", "--k", "2", "--dataset", "fixture"]) == 0

    out = capsys.readouterr().out
    assert f"Patient ID: {ROSA}" in out
    assert out.count("--- #") == 2


def test_search_lists_patients_and_asks_for_a_more_specific_one(services: SimpleNamespace,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    run_all()
    capsys.readouterr()

    assert main(["search", "--list-patients"]) == 0
    listed = capsys.readouterr().out
    assert ROSA in listed and TOM in listed
    assert main(["search", "any question", "--patient", "e"]) == 1      # in both names
    assert "matched 2 patients" in capsys.readouterr().out
