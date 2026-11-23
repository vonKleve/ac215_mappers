"""The RAG engine's query embedder: fastembed, for one of the models in MODELS.

The backend is injected: importing this module never downloads or loads a model.
Heavy model loading is deferred until a query reaches inference.
"""

import math
from collections.abc import Iterable, Sequence
from threading import Lock
from typing import Protocol

import numpy as np

from adapters.embeddings.fastembed_embedder import MODELS, FastEmbedEmbedder
from domains.retrieval.errors import ConfigurationError
from domains.retrieval.interfaces import QueryEmbedder
from domains.retrieval.models import IndexMetadata


class EmbeddingBackend(Protocol):
    model_name: str
    dim: int

    def embed_query(self, text: str) -> Iterable[float]: ...


class LazyFastEmbedBackend:
    """Loads the embedding model only when a query reaches inference."""

    def __init__(self, model_name: str, dim: int, cache_dir: str | None = None) -> None:
        self.model_name, self.dim = model_name, dim
        self._cache_dir = cache_dir
        self._embedder: FastEmbedEmbedder | None = None
        self._load_lock = Lock()

    def embed_query(self, text: str) -> Iterable[float]:
        return self._loaded().embed_query(text)

    def embed_documents(self, texts: Sequence[str]) -> list[np.ndarray]:
        """Chunk texts, embedded as ingestion embeds them (no query instruction), by the same model."""
        return self._loaded().embed_documents(texts)

    def _loaded(self) -> FastEmbedEmbedder:
        with self._load_lock:
            if self._embedder is None:
                embedder = FastEmbedEmbedder(self.model_name, self._cache_dir)
                if (embedder.model_name, embedder.dim) != (self.model_name, self.dim):
                    raise ConfigurationError("The embedding model returned an incompatible vector space.")
                self._embedder = embedder
        return self._embedder


class FastEmbedQueryEmbedder(QueryEmbedder):
    """Translate FastEmbed's query API to the RAG interface."""

    def __init__(self, backend: EmbeddingBackend) -> None:
        model = MODELS.get(backend.model_name)
        if model is None or backend.dim != model.dim:
            raise ConfigurationError(
                f"Unsupported embedding model {backend.model_name} with dimension {backend.dim}.")
        self._backend = backend
        self._metadata = IndexMetadata(
            model_id=backend.model_name,
            revision="unrecorded",
            dimension=backend.dim,
            normalization="unrecorded",
            metric="cosine",
            chunking_version="query-only",
            dataset_id="",
            index_version="",
        )

    @property
    def metadata(self) -> IndexMetadata:
        return self._metadata

    def embed(self, text: str) -> list[float]:
        if not text.strip():
            raise ValueError("query must not be blank")
        vector = [float(value) for value in self._backend.embed_query(text)]
        if len(vector) != self._metadata.dimension:
            raise ValueError("query vector has the wrong dimension")
        if not all(math.isfinite(value) for value in vector) or not any(vector):
            raise ValueError("query vector must contain finite values and be nonzero")
        return vector
