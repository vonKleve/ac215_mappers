from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from domains.retrieval.chunks import Chunk, RetrievedChunk


@dataclass
class DatasetInfo:
    dataset: str
    embedding_model: str
    chunk_count: int
    indexed_at: str


class ChunkStore(ABC):
    """Stores chunks with their embeddings and searches them, one patient at a time."""

    # ---- writing (used by ingestion) ----
    @abstractmethod
    def ensure_schema(self, dim: int) -> None:
        """Create tables if needed. `dim` is the embedding size of the model in use."""

    @abstractmethod
    def upsert(self, chunks: Sequence[Chunk], embeddings: Sequence[np.ndarray]) -> None: ...

    @abstractmethod
    def existing_ids(self, dataset: str) -> set[str]: ...

    @abstractmethod
    def delete_dataset(self, dataset: str) -> int: ...

    @abstractmethod
    def record_dataset(self, dataset: str, embedding_model: str) -> DatasetInfo: ...

    @abstractmethod
    def dataset_info(self, dataset: str) -> DatasetInfo | None: ...

    # ---- reading (used by retrieval) ----
    @abstractmethod
    def search(self, patient_id: str, query_embedding: np.ndarray, k: int = 5,
               resource_types: Sequence[str] | None = None,
               dataset: str | None = None) -> list[RetrievedChunk]:
        """Top-k chunks for ONE patient. patient_id is required: it is the privacy boundary.

        resource_types and dataset are optional filters, applied before the top-k is taken.
        dataset=None searches every dataset."""

    @abstractmethod
    def get(self, ids: Sequence[str]) -> list[Chunk]:
        """Chunks by ID, in the order given. Unknown IDs are left out (e.g. to check a citation)."""

    @abstractmethod
    def list_patients(self, dataset: str | None = None) -> list[tuple[str, str]]:
        """[(patient_id, description)] from the Patient chunks, optionally of one dataset."""

    @abstractmethod
    def stats(self) -> dict[str, dict[str, int]]:
        """{dataset: {resource_type: count}}"""
