"""Tier 1 metrics on small examples calculated by hand."""
import pytest
from pydantic import ValidationError

from map_evaluation.metrics import (
    average_precision_at_k,
    best_possible_recall_at_k,
    hit_at_k,
    mrr_at_k,
    precision_at_k,
    recall_at_k,
    score_question,
)
from map_evaluation.models import RankedChunk, RetrievalGold


def chunk(chunk_id: str, *source_ids: str) -> RankedChunk:
    return RankedChunk(chunk_id=chunk_id, source_ids=frozenset(source_ids or (chunk_id,)))


def misses(n: int) -> list[RankedChunk]:
    return [chunk(f"other-{i}") for i in range(n)]


LDL = [f"ldl-{i}" for i in range(9)]
# A trend question: 9 LDL readings, held by 9 single-reading chunks and 1 history chunk
TREND = RetrievalGold(
    gold_ids=frozenset(LDL),
    gold_chunks={"series:ldl": frozenset(LDL)} | {ldl: frozenset([ldl]) for ldl in LDL},
)
# A latest-value question: 1 reading, held by its own chunk and by the history chunk
LATEST = RetrievalGold(
    gold_ids=frozenset(["ldl-8"]),
    gold_chunks={"ldl-8": frozenset(["ldl-8"]), "series:ldl": frozenset(["ldl-8"])},
)


def test_perfect_latest_value_search_hits_the_precision_ceiling() -> None:
    ranked = [chunk("ldl-8"), chunk("series:ldl", *LDL)] + misses(6)

    assert precision_at_k(ranked, LATEST, 8) == 2 / 8 == 0.25
    assert hit_at_k(ranked, LATEST, 8) == 1.0
    assert mrr_at_k(ranked, LATEST, 8) == 1.0
    assert average_precision_at_k(ranked, LATEST, 8) == 1.0


def test_one_history_chunk_gives_full_recall_for_a_trend() -> None:
    ranked = [chunk("series:ldl", *LDL)] + misses(7)

    assert recall_at_k(ranked, TREND, 8) == 1.0
    assert precision_at_k(ranked, TREND, 8) == 1 / 8


def test_map_divides_by_gold_chunks_capped_at_k_not_by_gold_ids() -> None:
    # 10 chunks hold a gold ID, K = 8, so the denominator is 8 (not 9 gold IDs, not 10 chunks)
    ranked = [chunk("series:ldl", *LDL), chunk("ldl-0"), chunk("ldl-1")] + misses(5)

    assert average_precision_at_k(ranked, TREND, 8) == pytest.approx((1 + 1 + 1) / 8)


def test_map_rewards_hits_near_the_top() -> None:
    # Hits at ranks 1 and 3: (1/1 + 2/3) / min(2, 8)
    ranked = [chunk("ldl-8"), chunk("other"), chunk("series:ldl", *LDL)] + misses(5)

    assert average_precision_at_k(ranked, LATEST, 8) == pytest.approx((1 + 2 / 3) / 2)


def test_mrr_uses_the_rank_of_the_first_hit() -> None:
    ranked = misses(3) + [chunk("ldl-8")] + misses(4)

    assert mrr_at_k(ranked, LATEST, 8) == 0.25


def test_recall_counts_each_gold_id_once() -> None:
    gold = RetrievalGold(gold_ids=frozenset(["a", "b"]), gold_chunks={"a": frozenset(["a"]), "b": frozenset(["b"])})
    ranked = [chunk("a"), chunk("a#1", "a")]

    assert recall_at_k(ranked, gold, 8) == 0.5


def test_precision_divides_by_k_when_fewer_chunks_come_back() -> None:
    ranked = [chunk("ldl-0"), chunk("ldl-1")]

    assert precision_at_k(ranked, TREND, 8) == 2 / 8


def test_hits_below_k_do_not_count() -> None:
    ranked = misses(8) + [chunk("ldl-8")]

    scores = score_question(ranked, LATEST, 8)

    assert (scores.hit, scores.mrr, scores.recall, scores.average_precision) == (0.0, 0.0, 0.0, 0.0)
    assert hit_at_k(ranked, LATEST, 9) == 1.0


def test_empty_search_result_scores_zero() -> None:
    scores = score_question([], TREND, 8)

    assert (scores.recall, scores.precision, scores.mrr, scores.average_precision, scores.hit) == (0, 0, 0, 0, 0)


def test_best_possible_recall_with_and_without_a_history_chunk() -> None:
    singles_only = RetrievalGold(gold_ids=frozenset(LDL), gold_chunks={ldl: frozenset([ldl]) for ldl in LDL})

    assert best_possible_recall_at_k(TREND, 8) == 1.0
    assert best_possible_recall_at_k(singles_only, 8) == 8 / 9
    assert best_possible_recall_at_k(singles_only, 3) == 3 / 9


def test_gold_ids_that_no_chunk_holds_score_zero() -> None:
    # e.g. the chunker dropped the records: nothing can be found
    gold = RetrievalGold(gold_ids=frozenset(["lost"]))

    assert average_precision_at_k([chunk("other")], gold, 8) == 0.0
    assert best_possible_recall_at_k(gold, 8) == 0.0


def test_question_without_gold_ids_is_rejected() -> None:
    # Count, not-in-record, advice and other-person questions are not scored in Tier 1
    with pytest.raises(ValidationError):
        RetrievalGold(gold_ids=frozenset())


def test_gold_chunk_must_hold_only_gold_ids() -> None:
    with pytest.raises(ValidationError):
        RetrievalGold(gold_ids=frozenset(["a"]), gold_chunks={"x": frozenset(["b"])})


def test_k_must_be_positive() -> None:
    with pytest.raises(ValueError):
        recall_at_k([], TREND, 0)
