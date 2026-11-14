from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from domains.retrieval.embeddings.base import Embedder

EMBED_BATCH = 32   # texts per model call


@dataclass(frozen=True)
class EmbeddingModel:
    dim: int
    query_prefix: str   # put in front of search queries only; documents are embedded as they are


# The embedding models MAP supports. MiniLM was the first; bge-base-en-v1.5 won Tier 1 and runs next
# to it (compose.bge.yaml). Each model needs its own index: vectors of two models can't be compared.
MODELS = {
    "sentence-transformers/all-MiniLM-L6-v2": EmbeddingModel(dim=384, query_prefix=""),
    # bge v1.5 is trained with this instruction in front of short search queries
    "BAAI/bge-base-en-v1.5": EmbeddingModel(
        dim=768, query_prefix="Represent this sentence for searching relevant passages: "),
}


def query_text(model_name: str, text: str) -> str:
    """What a model embeds for a search query: its query instruction, if it has one, then the query."""
    model = MODELS.get(model_name)
    return (model.query_prefix if model else "") + text


class FastEmbedEmbedder(Embedder):
    """Local CPU embeddings via fastembed (ONNX, no PyTorch, no API key).

    The model downloads on first use into cache_dir (about 90 MB for MiniLM, 210 MB for bge-base).
    """

    def __init__(self, model_name: str, cache_dir: Path | str | None = None):
        from fastembed import TextEmbedding   # imported here: slow import, heavy package

        self._model_name = model_name
        if cache_dir is not None:
            Path(cache_dir).mkdir(parents=True, exist_ok=True)
        self._model = TextEmbedding(model_name=model_name,
                                    cache_dir=str(cache_dir) if cache_dir else None)
        self._dim = len(next(iter(self._model.embed(["dimension probe"]))))

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dim(self) -> int:
        return self._dim

    def embed_documents(self, texts: Sequence[str]) -> list[np.ndarray]:
        # Small model batches: each batch is padded to its longest text, and 256 long
        # chunks need several GB of attention memory (OOM in an 8 GB Docker VM)
        vectors = self._model.embed(list(texts), batch_size=EMBED_BATCH)
        return [np.asarray(v, dtype=np.float32) for v in vectors]

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed_documents([query_text(self._model_name, text)])[0]
