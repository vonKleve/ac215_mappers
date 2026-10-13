from abc import ABC, abstractmethod

from domains.retrieval.models import EvidenceItem, IndexMetadata


class QueryEmbedder(ABC):
    @property
    @abstractmethod
    def metadata(self) -> IndexMetadata:
        """Describe the embedding space used for queries."""

    @abstractmethod
    def embed(self, text: str) -> list[float]:
        """Embed a non-empty query in the configured vector space."""


class EvidenceStore(ABC):
    @abstractmethod
    def get_index_metadata(self, dataset_id: str, index_version: str) -> IndexMetadata:
        """Load the metadata describing an indexed dataset version."""

    @abstractmethod
    def search(
        self,
        *,
        query_embedding: list[float],
        patient_id: str,
        allowed_patient_ids: frozenset[str],
        dataset_id: str,
        index_version: str,
        top_k: int,
        min_score: float,
    ) -> list[EvidenceItem]:
        """Return evidence already restricted to the authorized patient scope."""


class DraftAnswerer(ABC):
    @abstractmethod
    def answer(self, prompt: str, evidence: list[EvidenceItem]) -> str:
        """Create a draft that is explicitly grounded in the supplied evidence."""
