"""Adapter for Eric's existing FastEmbed MiniLM query backend.

The backend is injected: importing this module never downloads or loads a model.
Heavy model loading is deferred until an authorized query reaches inference.
"""

import math
from collections.abc import Iterable
from threading import Lock
from typing import Protocol

from domains.retrieval.errors import ConfigurationError
from domains.retrieval.embeddings.fastembed_embedder import FastEmbedEmbedder
from domains.retrieval.interfaces import QueryEmbedder
from domains.retrieval.models import IndexMetadata


class MiniLMBackend(Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed_query(self, text: str) -> Iterable[float]: ...


class LazyMiniLMBackend:
    """Load Eric's embedder only when an authorized query reaches inference."""

    model_name = "sentence-transformers/all-MiniLM-L6-v2"
    dim = 384

    def __init__(self, cache_dir: str | None = None) -> None:
        self._cache_dir = cache_dir
        self._embedder: FastEmbedEmbedder | None = None
        self._load_lock = Lock()

    def embed_query(self, text: str) -> Iterable[float]:
        with self._load_lock:
            if self._embedder is None:
                embedder = FastEmbedEmbedder(self.model_name, self._cache_dir)
                if (embedder.model_name, embedder.dim) != (self.model_name, self.dim):
                    raise ConfigurationError("The ingestion embedder returned an incompatible vector space.")
                self._embedder = embedder
        return self._embedder.embed_query(text)


class MiniLMQueryEmbedder(QueryEmbedder):
    """Translate FastEmbed's query API to the existing RAG interface."""

    def __init__(self, backend: MiniLMBackend) -> None:
        if (backend.model_name, backend.dim) != (
            "sentence-transformers/all-MiniLM-L6-v2", 384,
        ):
            raise ConfigurationError("The ingestion adapter requires MiniLM with dimension 384.")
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
