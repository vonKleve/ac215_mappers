"""Opt-in, read-only bridge from Eric-shaped search results to RAG evidence.

No database connection or schema change happens here. Real integration still
requires Eric's dataset-scoped search and a trusted index metadata loader.
"""

import inspect
import math
import re
from collections.abc import Callable, Sequence
from datetime import date
from typing import Protocol

import psycopg

from domains.retrieval.errors import (
    ConfigurationError,
    DatabaseConnectionError,
    DatabaseUnavailableError,
    IndexCompatibilityError,
)
from domains.retrieval.interfaces import EvidenceStore
from domains.retrieval.models import EvidenceItem, IndexMetadata


def database_error(error: psycopg.Error) -> DatabaseUnavailableError:
    """The domain error for a psycopg error. psycopg raises OperationalError without an SQLSTATE
    when it has no connection (refused, timed out, lost); the server's own errors carry one."""
    if isinstance(error, psycopg.OperationalError) and error.sqlstate is None:
        return DatabaseConnectionError("The retrieval database cannot be reached.")
    return DatabaseUnavailableError("The retrieval database is unavailable.")


class RetrievedChunkView(Protocol):
    id: str
    patient_id: str
    resource_type: str
    date: date | None
    text: str
    source_ids: list[str]
    dataset: str
    distance: float


class DatasetScopedSearch(Protocol):
    def search(
        self, patient_id: str, query_embedding: list[float], k: int = 5,
        resource_types: Sequence[str] | None = None, *, dataset: str,
    ) -> Sequence[RetrievedChunkView]: ...


class IngestionEvidenceStore(EvidenceStore):
    """Adapt a dataset-scoped ChunkStore without replacing its ingestion API.

    metadata_loader must validate persisted metadata independently, including
    the stored vector dimension. It must not simply echo query configuration.
    """

    def __init__(
        self, store: DatasetScopedSearch, *,
        metadata_loader: Callable[[str, str], IndexMetadata], dimension: int,
    ) -> None:
        self._store = store
        self._metadata_loader = metadata_loader
        self._dimension = dimension   # the configured embedding model's

    def get_index_metadata(self, dataset_id: str, index_version: str) -> IndexMetadata:
        try:
            metadata = self._metadata_loader(dataset_id, index_version)
        except psycopg.Error as error:
            raise database_error(error) from error
        if (metadata.dataset_id, metadata.index_version) != (dataset_id, index_version):
            raise IndexCompatibilityError("Index metadata does not match the requested scope.")
        return metadata

    def search(
        self, *, query_embedding: list[float], patient_id: str,
        dataset_id: str, index_version: str, top_k: int, min_score: float,
    ) -> list[EvidenceItem]:
        if not patient_id.strip() or not dataset_id.strip() or not index_version.strip():
            raise ValueError("patient, dataset and version must not be blank")
        if not 1 <= top_k <= 20:
            raise ValueError("top_k must be between 1 and 20")
        if not math.isfinite(min_score) or not -1.0 <= min_score <= 1.0:
            raise ValueError("min_score must be finite and between -1 and 1")
        if (len(query_embedding) != self._dimension or not any(query_embedding)
                or not all(math.isfinite(value) for value in query_embedding)):
            raise ValueError(f"query vector must contain {self._dimension} finite values and be nonzero")

        # Never call the old patient-only search and then filter its top-k.
        parameter = inspect.signature(self._store.search).parameters.get("dataset")
        if parameter is None or parameter.kind not in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY,
        ):
            raise ConfigurationError("The ingestion store needs explicit dataset-scoped search.")
        try:
            rows = self._store.search(
                patient_id=patient_id, query_embedding=query_embedding,
                k=top_k, dataset=dataset_id,
            )
        except psycopg.Error as error:
            raise database_error(error) from error

        evidence: list[EvidenceItem] = []
        for row in rows:
            if row.patient_id != patient_id or row.dataset != dataset_id:
                raise IndexCompatibilityError("Search returned evidence outside the requested scope.")
            item = _to_evidence(row, index_version)
            if item.similarity_score >= min_score:
                evidence.append(item)
        return evidence


def _to_evidence(chunk: RetrievedChunkView, index_version: str) -> EvidenceItem:
    distance = float(chunk.distance)
    if not math.isfinite(distance) or not -1e-6 <= distance <= 2.0 + 1e-6:
        raise IndexCompatibilityError("Search returned an invalid cosine distance.")
    if not chunk.source_ids:
        raise IndexCompatibilityError("The retrieved chunk has no original source references.")

    source_type = "Observation" if chunk.resource_type == "ObservationSeries" else chunk.resource_type
    references = [source if "/" in source else f"{source_type}/{source}"
                  for source in chunk.source_ids]
    if chunk.resource_type == "ObservationSeries" and any(
        not reference.startswith("Observation/") for reference in references
    ):
        raise IndexCompatibilityError("Observation series must cite original Observations.")
    if not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9]*/[A-Za-z0-9.-]{1,64}", reference)
               for reference in references):
        raise IndexCompatibilityError("The retrieved chunk has invalid FHIR source references.")

    return EvidenceItem(
        evidence_id=f"{chunk.dataset}:{index_version}:{chunk.id}",
        patient_id=chunk.patient_id,
        resource_type=chunk.resource_type,
        resource_id=references[0].split("/", 1)[1],
        chunk_id=chunk.id,
        text=chunk.text,
        event_time=None,  # Eric stores a DATE, not an exact clinical timestamp.
        source_reference=references[0],  # Legacy primary reference; all sources below.
        source_uri=None,
        similarity_score=max(-1.0, min(1.0, 1.0 - distance)),
        dataset_id=chunk.dataset,
        index_version=index_version,
        metadata={
            "source_ids": list(chunk.source_ids),
            "source_references": references,
            "source_date": chunk.date.isoformat() if chunk.date is not None else None,
        },
    )
