# The chunk text of records an answer cited, from the dataset the record search reads
# (POST /api/v1/rag/chunks). The Tier 2 judge checks MAP's claims against this text; in the cloud
# it can't reach Cloud SQL, so it asks app.
from dataclasses import dataclass

import psycopg

from adapters.store.ingestion_adapter import database_error
from application import wiring
from application.rag_config import RAGSettings


@dataclass(frozen=True)
class RecordChunk:
    record_id: str   # as asked: "Type/id", as MAP cites it, or a bare FHIR ID
    chunk_id: str
    text: str


# The dataset read, and one chunk per record that has one, in the order asked (repeats once).
# Raises DatabaseUnavailableError when Postgres can't answer.
def chunks_for_records(settings: RAGSettings, patient_id: str, record_ids: list[str]) -> tuple[str, list[RecordChunk]]:
    # Chunks are keyed by the bare FHIR ID; a citation adds its type ("Observation/<id>")
    asked = {record: record.split("/", 1)[-1] for record in dict.fromkeys(record_ids)}
    try:
        found = wiring.chunk_store(settings).record_chunks(patient_id, settings.dataset_id,
                                                           sorted(set(asked.values())))
    except psycopg.Error as error:
        raise database_error(error) from error
    chunks = [RecordChunk(record, *found[fhir_id]) for record, fhir_id in asked.items() if fhir_id in found]
    return settings.dataset_id, chunks
