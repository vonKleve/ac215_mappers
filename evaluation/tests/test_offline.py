"""Offline search: same top K, scoping and character budget as the backend, with a fake embedder."""
import json

import pytest

np = pytest.importorskip("numpy", reason="needs the offline dependency group")

from map_evaluation import offline
from map_evaluation.models import EvalQuestion
from map_evaluation.runner import evaluate

VOCAB = ["bmi", "ldl", "flu", "history", "hbA1c"]


class WordCounts:
    """Each text becomes its counts of a few words; prefixes are recorded so tests can check them."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def embed(self, texts):
        self.calls.append(list(texts))
        return np.asarray([[t.lower().count(w.lower()) + 0.01 for w in VOCAB] for t in texts], dtype=np.float32)


def chunk(cid, patient, text, sources=None, dataset="ds"):
    return offline.Chunk(id=cid, patient_id=patient, dataset=dataset, resource_type="Observation",
                         text=text, source_ids=tuple(sources or [cid]))


CHUNKS = [
    chunk("a1", "A", "BMI 31"), chunk("a2", "A", "LDL 120"), chunk("a3", "A", "flu shot"),
    chunk("a4", "A", "BMI history: BMI 30, BMI 31", sources=["a1", "a0"]),
    chunk("b1", "B", "BMI 25 BMI BMI"),
]


def test_load_chunks_filters_dataset_and_patients(tmp_path):
    path = tmp_path / "chunks.jsonl"
    rows = [{"id": "x", "patient_id": "A", "resource_type": "Patient", "date": None, "text": "t",
             "source_ids": ["x"], "dataset": "ds"},
            {"id": "y", "patient_id": "B", "resource_type": "Patient", "date": None, "text": "t",
             "source_ids": ["y"], "dataset": "ds"},
            {"id": "z", "patient_id": "A", "resource_type": "Patient", "date": None, "text": "t",
             "source_ids": ["z"], "dataset": "other"}]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n\n", encoding="utf-8")
    assert [c.id for c in offline.load_chunks(path, "ds")] == ["x", "y"]
    assert [c.id for c in offline.load_chunks(path, "ds", {"A"})] == ["x"]


def test_search_is_scoped_to_the_patient_and_ranked_by_cosine():
    index = offline.build_index(offline.ModelSpec("m"), CHUNKS, WordCounts())
    response = index.search("latest BMI", "A", 3)
    ids = [e.chunk_id for e in response.evidence]
    assert ids[:2] == ["a4", "a1"] or ids[:2] == ["a1", "a4"]
    assert "b1" not in ids and len(ids) == 3
    assert all(e.patient_id == "A" and e.dataset_id == "ds" for e in response.evidence)
    assert response.evidence[0].metadata["source_ids"]
    assert response.query_metadata.embedding_model_id == "m"


def test_k_larger_than_the_patient_returns_every_chunk():
    index = offline.build_index(offline.ModelSpec("m"), CHUNKS, WordCounts())
    assert len(index.search("BMI", "B", 20).evidence) == 1
    with pytest.raises(ValueError):
        index.search("BMI", "B", 21)
    with pytest.raises(KeyError):
        index.search("BMI", "nobody", 5)


def test_prefixes_are_added_to_queries_and_documents():
    embedder = WordCounts()
    index = offline.build_index(offline.ModelSpec("m", query_prefix="q: ", document_prefix="d: "),
                                CHUNKS, embedder)
    index.search("BMI", "A", 1)
    assert all(text.startswith("d: ") for text in embedder.calls[0])
    assert embedder.calls[-1] == ["q: BMI"]


def test_delivered_skips_chunks_over_the_budget_like_the_context_builder():
    chunks = [chunk("1", "A", "x" * 6), chunk("2", "A", "x" * 5), chunk("3", "A", "x" * 4)]
    assert offline.delivered_ids(chunks, 10) == ["1", "3"]
    assert offline.delivered_ids(chunks, 100) == ["1", "2", "3"]


def test_embeddings_are_cached_per_model_and_chunk_texts(tmp_path):
    embedder = WordCounts()
    spec = offline.ModelSpec("org/m")
    first = offline.embed_chunks(spec, CHUNKS, embedder, tmp_path)
    second = offline.embed_chunks(spec, CHUNKS, embedder, tmp_path)
    assert len(embedder.calls) == 1 and np.array_equal(first, second)
    offline.embed_chunks(spec, CHUNKS[:-1], embedder, tmp_path)          # different chunks, new file
    offline.embed_chunks(offline.ModelSpec("org/m", document_prefix="d: "), CHUNKS, embedder, tmp_path)
    assert len(embedder.calls) == 3 and len(list(tmp_path.glob("org--m-*.npy"))) == 3
    assert np.allclose(np.linalg.norm(first, axis=1), 1.0)


def test_one_index_holds_one_dataset():
    with pytest.raises(ValueError):
        offline.build_index(offline.ModelSpec("m"), [CHUNKS[0], chunk("o", "A", "BMI", dataset="other")],
                            WordCounts())


def test_runner_scores_the_offline_search():
    question = EvalQuestion.model_validate({
        "qid": "q", "question": "BMI history", "question_type": "trend", "patient_id": "A", "split": "dev",
        "gold": {"gold_ids": ["a0", "a1"], "gold_chunks": {"a4": ["a0", "a1"], "a1": ["a1"]}}})
    index = offline.build_index(offline.ModelSpec("m"), CHUNKS, WordCounts())
    [result] = evaluate([question], search=index.search, k=1)
    assert result.found.recall == 1.0 and result.out_of_scope_chunks == 0
    assert result.found_chunk_ids == ["a4"]


def test_the_backend_model_is_compared_first():
    assert next(iter(offline.MODELS)) == offline.BACKEND_MODEL


def test_length_batches_cover_every_text_once_and_cap_padded_size():
    texts = ["x" * n for n in (5, 300, 1, 40, 4000, 3, 3)]
    batches = offline.length_batches(texts, batch_size=3, batch_chars=100)
    assert sorted(i for b in batches for i in b) == list(range(len(texts)))
    assert all(len(b) <= 3 for b in batches)
    assert all(len(b) == 1 or len(b) * max(len(texts[i]) for i in b) <= 100 for b in batches)
    assert batches[0] == [2, 5, 6]          # shortest first
