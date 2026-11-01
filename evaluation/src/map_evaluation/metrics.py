"""Tier 1 retrieval metrics, as defined in the MAP Evaluation Method page.

Recall@K counts gold IDs: one history chunk can cover a whole trend. Every other metric
counts chunks: a chunk is a hit when it holds at least one gold ID.
"""
from collections.abc import Sequence

from map_evaluation.models import QuestionScores, RankedChunk, RetrievalGold


def _top(ranked: Sequence[RankedChunk], k: int) -> Sequence[RankedChunk]:
    if k < 1:
        raise ValueError("k must be at least 1")
    return ranked[:k]


def _hits(ranked: Sequence[RankedChunk], gold: RetrievalGold, k: int) -> list[bool]:
    return [bool(chunk.source_ids & gold.gold_ids) for chunk in _top(ranked, k)]


def recall_at_k(ranked: Sequence[RankedChunk], gold: RetrievalGold, k: int) -> float:
    found = set().union(*(chunk.source_ids for chunk in _top(ranked, k))) & gold.gold_ids
    return len(found) / len(gold.gold_ids)


def precision_at_k(ranked: Sequence[RankedChunk], gold: RetrievalGold, k: int) -> float:
    # Divided by K even when the search returned fewer chunks
    return sum(_hits(ranked, gold, k)) / k


def mrr_at_k(ranked: Sequence[RankedChunk], gold: RetrievalGold, k: int) -> float:
    for rank, hit in enumerate(_hits(ranked, gold, k), start=1):
        if hit:
            return 1 / rank
    return 0.0


def average_precision_at_k(ranked: Sequence[RankedChunk], gold: RetrievalGold, k: int) -> float:
    """Sum of precision@rank at each hit rank, divided by min(chunks that hold a gold ID, K)."""
    denominator = min(len(gold.gold_chunks), k)
    if denominator == 0:
        return 0.0
    total, hits_so_far = 0.0, 0
    for rank, hit in enumerate(_hits(ranked, gold, k), start=1):
        if hit:
            hits_so_far += 1
            total += hits_so_far / rank
    return total / denominator


def hit_at_k(ranked: Sequence[RankedChunk], gold: RetrievalGold, k: int) -> float:
    return 1.0 if any(_hits(ranked, gold, k)) else 0.0


def best_possible_recall_at_k(gold: RetrievalGold, k: int) -> float:
    """The highest Recall@K any search could reach, picking K of the chunks that hold gold IDs.

    Greedy: take the chunk that adds the most uncovered gold IDs, K times. This is exact when
    every two gold chunks are either disjoint or one holds the other (single records and the
    history chunk of their series); otherwise it is a lower bound.
    """
    if k < 1:
        raise ValueError("k must be at least 1")
    covered: set[str] = set()
    remaining = list(gold.gold_chunks.values())
    for _ in range(k):
        best = max(remaining, key=lambda held: len(held - covered), default=None)
        if best is None or not best - covered:
            break
        covered |= best
        remaining.remove(best)
    return len(covered) / len(gold.gold_ids)


def score_question(ranked: Sequence[RankedChunk], gold: RetrievalGold, k: int) -> QuestionScores:
    return QuestionScores(
        k=k,
        recall=recall_at_k(ranked, gold, k),
        precision=precision_at_k(ranked, gold, k),
        mrr=mrr_at_k(ranked, gold, k),
        average_precision=average_precision_at_k(ranked, gold, k),
        hit=hit_at_k(ranked, gold, k),
        best_possible_recall=best_possible_recall_at_k(gold, k),
    )
