"""Embed chunks and store them in the vector store (pgvector in ehr_db).

Safe to re-run: chunks already stored for the dataset are skipped, so an
interrupted run picks up where it stopped. Use reset=True after changing the
chunker, so changed chunks get re-embedded.
"""
import json
import time
from collections.abc import Iterator
from pathlib import Path

from domains.retrieval.embeddings.base import Embedder
from domains.retrieval.chunks import Chunk
from domains.retrieval.store.base import ChunkStore

BATCH = 256


def read_chunks(path: Path) -> Iterator[Chunk]:
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield Chunk(**json.loads(line))


def index_chunks(chunks_path: Path, dataset: str, store: ChunkStore, embedder: Embedder,
                 reset: bool = False, limit: int | None = None) -> int:
    store.ensure_schema(embedder.dim)
    info = store.dataset_info(dataset)
    if info and info.embedding_model != embedder.model_name and not reset:
        raise RuntimeError(
            f"'{dataset}' was indexed with {info.embedding_model}, but the current model is "
            f"{embedder.model_name}. Re-run with --reset to re-embed it.")
    if reset:
        print(f"reset: deleted {store.delete_dataset(dataset)} existing chunks of '{dataset}'")

    existing = store.existing_ids(dataset)
    todo = [c for c in read_chunks(chunks_path) if c.dataset == dataset and c.id not in existing]
    if limit:
        todo = todo[:limit]
    print(f"{len(existing)} chunks of '{dataset}' already stored; embedding {len(todo)} more "
          f"with {embedder.model_name}")

    start = time.monotonic()
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        store.upsert(batch, embedder.embed_documents([c.text for c in batch]))
        done = i + len(batch)
        rate = done / max(time.monotonic() - start, 1e-6)
        print(f"  {done}/{len(todo)}  ({rate:.0f} chunks/s, "
              f"~{(len(todo) - done) / rate / 60:.1f} min left)")

    info = store.record_dataset(dataset, embedder.model_name)
    print(f"done: '{dataset}' has {info.chunk_count} chunks in the vector store")
    return len(todo)
