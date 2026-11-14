"""MiniLM and bge-base side by side: settings, the query instruction, and the checks that keep each
model on its own index (no model download or database needed)."""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from adapters.embeddings.fastembed_embedder import query_text
from adapters.embeddings.query_embedder import FastEmbedQueryEmbedder
from adapters.store.ingestion_metadata import IngestionIndexMetadata
from application.rag_config import RAGSettings
from domains.retrieval.errors import ConfigurationError, IndexCompatibilityError

MINILM, BGE = "sentence-transformers/all-MiniLM-L6-v2", "BAAI/bge-base-en-v1.5"
ENV = {
    "DATABASE_URL": "postgresql://user:password@db:5432/ehr_db_bge", "EMBEDDING_MODEL": BGE,
    "MODEL_CACHE_DIR": "/models", "RAG_DATASET_ID": "synthea-boston-1k-test", "RAG_INDEX_VERSION": "unrecorded",
    "RAG_EMBEDDING_REVISION": "unrecorded", "RAG_EMBEDDING_DIMENSION": "768", "RAG_TOP_K": "5",
    "RAG_MIN_SCORE": "0.0", "RAG_CONTEXT_CHAR_BUDGET": "20000",
}


def test_bge_settings_are_accepted():
    settings = RAGSettings.from_env(ENV)
    assert (settings.embedding_model_id, settings.embedding_dimension) == (BGE, 768)


def test_a_model_with_another_models_dimension_is_rejected():
    with pytest.raises(ConfigurationError, match="embedding"):
        RAGSettings.from_env({**ENV, "RAG_EMBEDDING_DIMENSION": "384"})


def test_only_bge_queries_get_the_instruction():
    assert query_text(BGE, "my latest bmi") == "Represent this sentence for searching relevant passages: my latest bmi"
    assert query_text(MINILM, "my latest bmi") == "my latest bmi"


class Backend:
    def __init__(self, model_name, dim):
        self.model_name, self.dim = model_name, dim

    def embed_query(self, text):
        return [1.0] + [0.0] * (self.dim - 1)


def test_the_query_embedder_takes_a_supported_model_at_its_dimension():
    assert len(FastEmbedQueryEmbedder(Backend(BGE, 768)).embed("my latest bmi")) == 768
    with pytest.raises(ConfigurationError):
        FastEmbedQueryEmbedder(Backend(BGE, 384))
    with pytest.raises(ConfigurationError):
        FastEmbedQueryEmbedder(Backend("some/other-model", 768))


class Store:
    """An index that was built with `model` into a vector(`dim`) column."""

    def __init__(self, model, dim):
        self.model, self.dim = model, dim

    def dataset_info(self, dataset_id):
        return SimpleNamespace(dataset=dataset_id, embedding_model=self.model)

    @contextmanager
    def connection(self, vectors=True):
        yield SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: (self.dim,)))


def test_the_app_only_searches_an_index_built_with_its_model():
    assert IngestionIndexMetadata(Store(BGE, 768), BGE, 768)("ds", "unrecorded").dimension == 768
    with pytest.raises(IndexCompatibilityError, match="different embedding model"):
        IngestionIndexMetadata(Store(MINILM, 768), BGE, 768)("ds", "unrecorded")   # MiniLM vectors
    with pytest.raises(IndexCompatibilityError, match="768"):
        IngestionIndexMetadata(Store(BGE, 384), BGE, 768)("ds", "unrecorded")      # MiniLM-sized column
