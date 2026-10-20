"""Ingestion use cases: load FHIR bundles into HAPI, chunk them, index the chunks into pgvector.

Plus the read-only checks the CLI offers (stats, one patient's search). No argument parsing
or result printing here; the ingestion steps themselves still print their progress.
"""
import re
from collections.abc import Callable, Collection
from pathlib import Path

from application import wiring
from application.settings import Settings
from domains.retrieval.chunks import RetrievedChunk
from domains.retrieval.store.base import DatasetInfo
from ingestion.chunker import build_chunks
from ingestion.fhir_loader import UnknownPatientsError, load_directory  # the CLI catches the error
from ingestion.indexer import index_chunks


class ChunksNotFoundError(Exception):
    """index needs the chunks.jsonl written by the chunk step."""

    def __init__(self, path: Path):
        self.path = path
        super().__init__(f"{path} not found: run the 'chunk' command first.")


def processed_dir(settings: Settings, dataset: str) -> Path:
    return settings.data_dir / "processed" / dataset


def load_hapi(settings: Settings, fhir_dir: Path, limit: int | None = None,
              force: bool = False, patients: Collection[str] | None = None) -> set[str]:
    """Returns the bundle file names that failed to load. patients: only these (by patient ID)."""
    report = load_directory(wiring.hapi_client(settings), fhir_dir, limit=limit, force=force,
                            patients=patients)
    return set(report.failed)


def chunk(settings: Settings, fhir_dir: Path, dataset: str, limit: int | None = None,
          exclude: set[str] = frozenset(), patients: Collection[str] | None = None) -> Path:
    return build_chunks(fhir_dir, processed_dir(settings, dataset), dataset,
                        limit=limit, exclude=exclude, patients=patients)


def index(settings: Settings, dataset: str, reset: bool = False, limit: int | None = None) -> int:
    chunks_path = processed_dir(settings, dataset) / "chunks.jsonl"
    if not chunks_path.exists():
        raise ChunksNotFoundError(chunks_path)
    return index_chunks(chunks_path, dataset, wiring.chunk_store(settings),
                        wiring.document_embedder(settings), reset=reset, limit=limit)


def ingest_dataset(settings: Settings, fhir_dir: Path, dataset: str, limit: int | None = None,
                   reset: bool = False,
                   on_load_failed: Callable[[set[str]], None] | None = None,
                   patients: Collection[str] | None = None) -> set[str]:
    """load-hapi, then chunk, then index. Returns the bundles that failed to load.

    on_load_failed is called right after the load step if any bundle failed (before chunking).
    patients: only these patients (by patient ID), in both HAPI and the chunks.
    """
    failed = load_hapi(settings, fhir_dir, limit=limit, patients=patients)
    if failed and on_load_failed:
        on_load_failed(failed)
    # Patients that failed to load are left out, so every chunk can be looked up in
    # HAPI. Run chunk() on its own to chunk everything regardless.
    chunk(settings, fhir_dir, dataset, limit=limit, exclude=failed, patients=patients)
    index(settings, dataset, reset=reset)
    return failed


# ---------- read-only checks ----------

def index_stats(settings: Settings) -> list[tuple[str, dict[str, int], DatasetInfo | None]]:
    """(dataset, chunks per resource type, dataset info) for every dataset in the vector store."""
    store = wiring.chunk_store(settings)
    return [(dataset, by_type, store.dataset_info(dataset))
            for dataset, by_type in store.stats().items()]


def list_patients(settings: Settings) -> list[tuple[str, str]]:
    return wiring.chunk_store(settings).list_patients()


def match_patients(patients: list[tuple[str, str]], query: str) -> list[tuple[str, str]]:
    """Patients whose ID starts with query, or whose description contains its name part
    (digits ignored)."""
    needle = query.lower()
    name = re.sub(r"\d+", "", needle).strip()
    return [(pid, d) for pid, d in patients
            if pid.startswith(needle) or (name and name in d.lower())]


def search_patient(settings: Settings, patient_id: str, question: str, k: int = 5,
                   resource_types: list[str] | None = None,
                   dataset: str | None = None) -> list[RetrievedChunk]:
    store = wiring.chunk_store(settings)
    embedder = wiring.document_embedder(settings)
    return store.search(patient_id, embedder.embed_query(question), k=k,
                        resource_types=resource_types, dataset=dataset)
