from abc import ABC, abstractmethod
from collections.abc import Sequence

import numpy as np


class Embedder(ABC):
    """Turns text into vectors. Documents and queries must use the same model."""

    @property
    @abstractmethod
    def model_name(self) -> str: ...

    @property
    @abstractmethod
    def dim(self) -> int: ...

    @abstractmethod
    def embed_documents(self, texts: Sequence[str]) -> list[np.ndarray]: ...

    @abstractmethod
    def embed_query(self, text: str) -> np.ndarray: ...
