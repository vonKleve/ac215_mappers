"""Offline record search, to compare embedding models without re-indexing the backend.

The backend's pgvector table holds one embedding model (and one vector size) at a time, so
comparing models through it would mean re-indexing the shared database for each one. This
module repeats what the backend's search does, in memory, from the same chunks.jsonl:

  search     exact cosine distance over one patient's chunks of one dataset, top K
             (adapters/store/chunk_store.py: no approximate index, patient filter in WHERE)
  delivered  skip, in rank order, each chunk that does not fit the character budget
             (domains/retrieval/context.py ContextBuilder)

It returns the backend's SearchResponse shape, so the Tier 1 runner, metrics and W&B logging
are reused unchanged. Run the backend's model (MiniLM) here and through the backend to check
that both give the same scores.
"""
import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from map_evaluation.client import SearchedChunk, SearchMetadata, SearchResponse

BACKEND_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
BACKEND_CHAR_BUDGET = 20000   # RAG_CONTEXT_CHAR_BUDGET in backend/.env.local-docker and infra/env/app.yaml


@dataclass(frozen=True)
class ModelSpec:
    """An embedding model and the text it expects before queries and documents.

    Retrieval models trained with instructions (BGE, Arctic, Nomic, E5) score worse without them.
    MiniLM has none, and the backend adds none.
    """
    name: str
    query_prefix: str = ""
    document_prefix: str = ""


BGE_QUERY = "Represent this sentence for searching relevant passages: "

# All run on CPU through fastembed (ONNX), like the backend's embedder
MODELS: dict[str, ModelSpec] = {spec.name: spec for spec in (
    ModelSpec(BACKEND_MODEL),                                         # 384 dims, the current model
    ModelSpec("BAAI/bge-small-en-v1.5", query_prefix=BGE_QUERY),      # 384 dims
    ModelSpec("snowflake/snowflake-arctic-embed-s", query_prefix=BGE_QUERY),   # 384 dims
    ModelSpec("BAAI/bge-base-en-v1.5", query_prefix=BGE_QUERY),       # 768 dims
    ModelSpec("nomic-ai/nomic-embed-text-v1.5",                       # 768 dims
              query_prefix="search_query: ", document_prefix="search_document: "),
)}


class TextEmbedder(Protocol):
    def embed(self, texts: Sequence[str]) -> np.ndarray: ...


class FastEmbedTexts:
    """fastembed's TextEmbedding, as one float32 matrix. Imported on use: it is a heavy package."""

    def __init__(self, model_name: str, cache_dir: Path | None = None, batch_size: int = 32,
                 batch_chars: int = 8000) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name=model_name, cache_dir=str(cache_dir) if cache_dir else None)
        self._batch_size = batch_size
        self._batch_chars = batch_chars

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        vectors: list[np.ndarray | None] = [None] * len(texts)
        for batch in length_batches(texts, self._batch_size, self._batch_chars):
            for i, vector in zip(batch, self._model.embed([texts[i] for i in batch], batch_size=len(batch))):
                vectors[i] = vector
        return np.asarray(vectors, dtype=np.float32)


def length_batches(texts: Sequence[str], batch_size: int, batch_chars: int) -> list[list[int]]:
    """Indices of texts, shortest first, in batches of at most batch_size texts and about batch_chars
    characters once padded (each text is padded to the batch's longest). Long-context models (Nomic:
    8192 tokens) would otherwise pad 32 texts to a 15,000-character lab history and run out of memory.
    """
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    batches: list[list[int]] = []
    for i in order:
        if batches and len(batches[-1]) < batch_size and (len(batches[-1]) + 1) * len(texts[i]) <= batch_chars:
            batches[-1].append(i)
        else:
            batches.append([i])
    return batches


@dataclass(frozen=True)
class Chunk:
    id: str
    patient_id: str
    dataset: str
    resource_type: str
    text: str
    source_ids: tuple[str, ...]


def load_chunks(path: Path, dataset: str, patients: set[str] | None = None) -> list[Chunk]:
    """The chunks of one dataset, optionally of some patients only, in file order."""
    chunks = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            if row["dataset"] == dataset and (patients is None or row["patient_id"] in patients):
                chunks.append(Chunk(id=row["id"], patient_id=row["patient_id"], dataset=row["dataset"],
                                    resource_type=row["resource_type"], text=row["text"],
                                    source_ids=tuple(row["source_ids"])))
    return chunks


def _normalized(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if not np.all(np.isfinite(vectors)) or np.any(norms == 0):
        raise ValueError("embeddings must be finite and nonzero")
    return vectors / norms


def _cache_key(spec: ModelSpec, chunks: Sequence[Chunk]) -> str:
    digest = hashlib.sha256(json.dumps([spec.name, spec.document_prefix]).encode())
    for chunk in chunks:
        digest.update(chunk.id.encode() + b"\0" + chunk.text.encode() + b"\0")
    return digest.hexdigest()[:16]


def embed_chunks(spec: ModelSpec, chunks: Sequence[Chunk], embedder: TextEmbedder,
                 cache_dir: Path | None = None) -> np.ndarray:
    """Unit-length document vectors, one row per chunk. Cached on disk by model, prefix and chunk texts."""
    cache = None
    if cache_dir is not None:
        slug = spec.name.replace("/", "--")
        cache = cache_dir / f"{slug}-{_cache_key(spec, chunks)}.npy"
        if cache.exists():
            return np.load(cache)
    vectors = _normalized(embedder.embed([spec.document_prefix + chunk.text for chunk in chunks]))
    if cache is not None:
        cache.parent.mkdir(parents=True, exist_ok=True)
        np.save(cache, vectors)
    return vectors


def delivered_ids(chunks: Sequence[Chunk], budget: int) -> list[str]:
    """The backend's ContextBuilder: keep chunks in rank order, skipping each one that does not fit."""
    kept, used = [], 0
    for chunk in chunks:
        if chunk.id in kept or used + len(chunk.text) > budget:
            continue
        kept.append(chunk.id)
        used += len(chunk.text)
    return kept


class OfflineIndex:
    """Exact cosine search over in-memory chunk vectors, scoped to one patient like the backend's."""

    def __init__(self, spec: ModelSpec, chunks: Sequence[Chunk], vectors: np.ndarray,
                 embed_query: Callable[[str], np.ndarray], *, char_budget: int = BACKEND_CHAR_BUDGET) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("one vector per chunk")
        if not chunks:
            raise ValueError("no chunks to search")
        datasets = {chunk.dataset for chunk in chunks}
        if len(datasets) != 1:
            raise ValueError("an index holds one dataset")
        self._spec = spec
        self._dataset = datasets.pop()
        self._chunks = list(chunks)
        self._vectors = vectors
        self._embed_query = embed_query
        self._budget = char_budget
        self._rows: dict[str, np.ndarray] = {}
        for row, chunk in enumerate(self._chunks):
            self._rows.setdefault(chunk.patient_id, []).append(row)
        self._rows = {patient: np.asarray(rows) for patient, rows in self._rows.items()}

    def search(self, question: str, patient_id: str, k: int) -> SearchResponse:
        if not 1 <= k <= 20:
            raise ValueError("top_k must be between 1 and 20")   # the backend's limit
        rows = self._rows.get(patient_id)
        if rows is None:
            raise KeyError(f"no chunks for patient {patient_id}")
        query = _normalized(np.asarray(self._embed_query(self._spec.query_prefix + question),
                                       dtype=np.float32)[None, :])[0]
        distances = 1.0 - self._vectors[rows] @ query
        # Stable sort, so equal distances keep file order
        top = [self._chunks[i] for i in rows[np.argsort(distances, kind="stable")[:k]]]
        return SearchResponse(
            evidence=[SearchedChunk(chunk_id=c.id, patient_id=c.patient_id, dataset_id=c.dataset,
                                    resource_id=c.source_ids[0], metadata={"source_ids": list(c.source_ids)})
                      for c in top],
            delivered_chunk_ids=delivered_ids(top, self._budget),
            context_char_budget=self._budget,
            query_metadata=SearchMetadata(dataset_id=self._dataset, embedding_model_id=self._spec.name),
        )


def build_index(spec: ModelSpec, chunks: Sequence[Chunk], embedder: TextEmbedder, *,
                cache_dir: Path | None = None, char_budget: int = BACKEND_CHAR_BUDGET) -> OfflineIndex:
    vectors = embed_chunks(spec, chunks, embedder, cache_dir)
    return OfflineIndex(spec, chunks, vectors, lambda text: embedder.embed([text])[0], char_budget=char_budget)
