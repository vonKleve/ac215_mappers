import math

import pytest

from domains.retrieval.embeddings.provider import TokenHashEmbeddingProvider


def test_embedding_is_deterministic_and_has_configured_dimension() -> None:
    provider = TokenHashEmbeddingProvider(dimension=32)

    first = provider.embed("Blood pressure was measured today.")
    second = provider.embed("Blood pressure was measured today.")

    assert first == second
    assert len(first) == 32


def test_non_empty_embedding_is_l2_normalized() -> None:
    vector = TokenHashEmbeddingProvider().embed("cholesterol result")

    norm = math.sqrt(sum(value * value for value in vector))

    assert norm == pytest.approx(1.0)


def test_shared_token_produces_positive_cosine_similarity() -> None:
    provider = TokenHashEmbeddingProvider()
    first = provider.embed("blood pressure")
    second = provider.embed("blood glucose")

    cosine_similarity = sum(left * right for left, right in zip(first, second, strict=True))

    assert cosine_similarity > 0.0


def test_metadata_uses_configured_identity_and_fixed_vector_rules() -> None:
    provider = TokenHashEmbeddingProvider(
        model_id="local-demo-embedder",
        revision="2026-10-09",
        dimension=64,
    )

    assert provider.metadata.model_id == "local-demo-embedder"
    assert provider.metadata.revision == "2026-10-09"
    assert provider.metadata.dimension == 64
    assert provider.metadata.normalization == "l2"
    assert provider.metadata.metric == "cosine"


@pytest.mark.parametrize("text", ["", "   ", "\t\n"])
def test_embedding_rejects_blank_text(text: str) -> None:
    with pytest.raises(ValueError, match="must not be blank"):
        TokenHashEmbeddingProvider().embed(text)
