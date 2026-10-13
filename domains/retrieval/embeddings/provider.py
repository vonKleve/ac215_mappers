import hashlib
import math
import re

from domains.retrieval.interfaces import QueryEmbedder
from domains.retrieval.models import IndexMetadata

# to catch continuous blocks of alphanumeric characters
_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")


class TokenHashEmbeddingProvider(QueryEmbedder):
    """Small deterministic embedding used only for the local synthetic-data baseline."""

    def __init__(
        self,
        model_id: str = "map-token-hash",
        revision: str = "v1",
        dimension: int = 128,
    ) -> None:
        if dimension <= 0:
            raise ValueError("dimension must be positive")
        self._metadata = IndexMetadata(
            model_id=model_id,
            revision=revision,
            dimension=dimension,
            normalization="l2",
            metric="cosine",
            chunking_version="query-only",
            dataset_id="",
            index_version="",
        )

    @property
    def metadata(self) -> IndexMetadata:
        return self._metadata

    def embed(self, text: str) -> list[float]:
        """
        Feature Hashing with Sign Random Projection and L2 Normalization. 
        """
        tokens = _TOKEN_PATTERN.findall(text.lower())
        if not tokens:
            raise ValueError("text must not be blank")

        vector = [0.0] * self._metadata.dimension
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:8], byteorder="big") % self._metadata.dimension
            sign = 1.0 if digest[8] & 1 else -1.0
            vector[bucket] += sign

        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]
