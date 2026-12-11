"""Re-index one patient: rebuild their chunks from what HAPI holds now, and embed only what changed.

Runs after every upload and delete. Reads Patient/<id>/$everything (all pages), chunks it with
the ingestion chunker, then, in the dataset the record search reads:
  - embeds and stores the chunks that are new or whose text changed,
  - deletes the patient's chunks that no longer exist,
  - leaves the rest alone, so re-indexing a large Synthea patient after a small upload is quick.
"""
from dataclasses import dataclass

from application import wiring
from application.rag_config import RAGSettings
from domains.retrieval.chunks import Chunk
from ingestion.chunker import process_resources
from ingestion.ports import FhirError

EVERYTHING_PAGE = 500   # resources per page of $everything
EMBED_BATCH = 64        # chunks per embedding call
# $everything also returns the practitioners, organizations and locations a record points to.
# A patient bundle from Synthea doesn't hold them (they're in shared bundles), so ingestion never
# chunked them for a patient; leave them out here too, so both give the same chunks.
NOT_THE_PATIENTS = frozenset({"Practitioner", "PractitionerRole", "Organization", "Location"})


class ReindexError(RuntimeError):
    """HAPI couldn't give the patient's record."""


@dataclass(frozen=True)
class ReindexReport:
    added: int       # new chunks, embedded
    changed: int     # chunks whose text changed, embedded again
    removed: int     # chunks deleted
    unchanged: int


def patient_resources(patient_id: str) -> list[dict]:
    """Every resource of the patient's record in HAPI, as it is now (not HAPI's cached search)."""
    client = wiring.api_upload_hapi_client()
    resources = []
    try:
        bundle = client.search(f"Patient/{patient_id}/$everything", {"_count": EVERYTHING_PAGE}, fresh=True)
        while bundle is not None:
            resources += [e["resource"] for e in bundle.get("entry", []) if "resource" in e]
            bundle = client.next_page(bundle)
    except FhirError as error:
        raise ReindexError(str(error)) from error
    return [r for r in resources if r.get("resourceType") not in NOT_THE_PATIENTS]


def patient_chunks(patient_id: str, dataset: str) -> list[Chunk]:
    built = process_resources(patient_resources(patient_id)) or []
    chunks, seen = [], set()
    for item in built:
        if item["id"] in seen:   # as ingestion does: IDs must be unique, which they should already be
            continue
        seen.add(item["id"])
        chunks.append(Chunk(**item, dataset=dataset))
    return chunks


def reindex_patient(patient_id: str) -> ReindexReport:
    settings = RAGSettings.from_env()
    store = wiring.chunk_store(settings)
    chunks = patient_chunks(patient_id, settings.dataset_id)
    stored = store.patient_chunk_texts(patient_id, settings.dataset_id)

    todo = [c for c in chunks if stored.get(c.id) != c.text]
    removed = sorted(set(stored) - {c.id for c in chunks})
    embedder = wiring.api_embedding_backend(settings)
    for start in range(0, len(todo), EMBED_BATCH):
        batch = todo[start:start + EMBED_BATCH]
        store.upsert(batch, embedder.embed_documents([c.text for c in batch]))
    store.delete_ids(settings.dataset_id, removed)

    added = sum(c.id not in stored for c in todo)
    return ReindexReport(added=added, changed=len(todo) - added, removed=len(removed),
                         unchanged=len(chunks) - len(todo))
