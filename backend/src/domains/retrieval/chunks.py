"""Data shapes shared by ingestion (writes chunks) and retrieval (reads them)."""
import datetime as dt

from pydantic import BaseModel


class Chunk(BaseModel):
    """One retrievable piece of a patient's record.

    id          what MAP cites: a FHIR resource ID (same ID as in HAPI),
                "<id>#<n>" for part n of a long note, "<id>#file" for a file link,
                or "series:<patient_id>:<name>" for a lab/vital history
    source_ids  FHIR IDs the chunk was built from (many for a history chunk)
    dataset     which dataset version produced it, e.g. "coherent-11-07-2022"
    """
    id: str
    patient_id: str
    resource_type: str
    date: dt.date | None = None
    text: str
    source_ids: list[str]
    dataset: str


class RetrievedChunk(Chunk):
    distance: float     # cosine distance to the query; lower = more similar
