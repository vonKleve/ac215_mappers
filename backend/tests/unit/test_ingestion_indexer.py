"""The indexer, with a fake embedding model and an in-memory store (ingestion_fixture): what it
writes for each chunk, and that a rerun resumes without embedding anything twice."""
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from ingestion.chunker import build_chunks
from ingestion.indexer import BATCH, index_chunks, read_chunks
from ingestion_fixture import FIXTURE_DIR, FakeEmbedder, InMemoryChunkStore


@pytest.fixture
def chunks_path(tmp_path: Path) -> Path:
    return build_chunks(FIXTURE_DIR, tmp_path / "processed", "fixture")


def test_every_chunk_is_written_with_its_patient_dataset_and_source_ids(chunks_path: Path) -> None:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()

    count = index_chunks(chunks_path, "fixture", store, embedder)

    expected = list(read_chunks(chunks_path))
    assert count == len(expected) > 30
    assert store.chunks("fixture") == expected      # ID, patient, type, date, text, source IDs, dataset
    assert store.schema_dims == [embedder.dim]
    for chunk, vector in store.rows.values():
        assert np.array_equal(vector, FakeEmbedder.vector(chunk.text))   # each chunk's own text
    info = store.dataset_info("fixture")
    assert (info.embedding_model, info.chunk_count) == ("fake-embedder", count)


def test_a_rerun_embeds_nothing(chunks_path: Path) -> None:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    index_chunks(chunks_path, "fixture", store, embedder)
    rows, batches = dict(store.rows), len(embedder.batches)

    assert index_chunks(chunks_path, "fixture", store, embedder) == 0

    assert store.rows == rows
    assert len(embedder.batches) == batches


def test_an_interrupted_run_resumes_where_it_stopped(chunks_path: Path) -> None:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    total = len(list(read_chunks(chunks_path)))

    first = index_chunks(chunks_path, "fixture", store, embedder, limit=10)   # stopped after 10
    rest = index_chunks(chunks_path, "fixture", store, embedder)

    assert (first, rest) == (10, total - 10)
    assert len(store.chunks("fixture")) == total
    assert set(Counter(embedder.embedded).values()) == {1}       # no chunk embedded twice


def test_a_dataset_indexed_with_another_model_needs_reset(chunks_path: Path) -> None:
    store = InMemoryChunkStore()
    count = index_chunks(chunks_path, "fixture", store, FakeEmbedder("model-a"))
    other = FakeEmbedder("model-b")

    with pytest.raises(RuntimeError, match="--reset"):
        index_chunks(chunks_path, "fixture", store, other)
    assert other.batches == []

    assert index_chunks(chunks_path, "fixture", store, other, reset=True) == count
    assert store.dataset_info("fixture").embedding_model == "model-b"
    assert len(store.chunks("fixture")) == count


def test_only_the_named_datasets_chunks_are_indexed(chunks_path: Path) -> None:
    line = json.loads(chunks_path.read_text(encoding="utf-8").splitlines()[0])
    with chunks_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line | {"id": "other-1", "dataset": "other"}) + "\n")
    store = InMemoryChunkStore()

    index_chunks(chunks_path, "fixture", store, FakeEmbedder())

    assert {dataset for dataset, _ in store.rows} == {"fixture"}


def test_chunks_are_embedded_in_batches(tmp_path: Path) -> None:
    path = tmp_path / "chunks.jsonl"
    path.write_text("".join(json.dumps({"id": f"c{i}", "patient_id": "p", "resource_type": "Observation",
                                        "text": f"reading {i}", "source_ids": [f"c{i}"], "dataset": "big"}) + "\n"
                            for i in range(BATCH * 2 + 10)), encoding="utf-8")
    embedder = FakeEmbedder()

    index_chunks(path, "big", InMemoryChunkStore(), embedder)

    assert [len(batch) for batch in embedder.batches] == [BATCH, BATCH, 10]
