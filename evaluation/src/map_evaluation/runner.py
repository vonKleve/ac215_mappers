"""Tier 1 runner: send each question to the record search and score what it found and what it delivered.

"Found" is the store's top K, before the context builder. "Delivered" is what is left after the
context builder skips the chunks that do not fit its character budget: what the model would see.
"""
import statistics
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from map_evaluation.client import SearchedChunk, SearchResponse
from map_evaluation.metrics import score_question
from map_evaluation.models import EvalQuestion, QuestionResult, QuestionScores, RankedChunk

Search = Callable[[str, str, int], SearchResponse]
METRICS = ("recall", "precision", "mrr", "average_precision", "hit", "best_possible_recall")


def load_questions(path: Path, split: str = "all") -> list[EvalQuestion]:
    """One question per line; blank lines are skipped. `split` keeps only dev or test questions."""
    questions = [EvalQuestion.model_validate_json(line)
                 for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [q for q in questions if split == "all" or q.split == split]


def _bare(source_id: str) -> str:
    return source_id.split("/", 1)[-1]   # "Observation/<id>" and "<id>" name the same record


def ranked_chunks(evidence: Iterable[SearchedChunk]) -> list[RankedChunk]:
    # The store puts every source FHIR ID in metadata; a chunk without them holds only its own record
    return [RankedChunk(chunk_id=item.chunk_id,
                        source_ids=frozenset(_bare(str(source)) for source in
                                             item.metadata.get("source_ids") or [item.resource_id]))
            for item in evidence]


def evaluate_question(question: EvalQuestion, *, search: Search, k: int,
                      clock: Callable[[], float] = time.perf_counter) -> QuestionResult:
    started = clock()
    response = search(question.question, question.patient_id, k)
    search_seconds = clock() - started

    by_id = {item.chunk_id: item for item in response.evidence}
    delivered = [by_id[chunk_id] for chunk_id in response.delivered_chunk_ids]
    dataset_id = response.query_metadata.dataset_id
    return QuestionResult(
        qid=question.qid,
        question_type=question.question_type,
        split=question.split,
        found=score_question(ranked_chunks(response.evidence), question.gold, k),
        delivered=score_question(ranked_chunks(delivered), question.gold, k),
        found_chunk_ids=[item.chunk_id for item in response.evidence],
        delivered_chunk_ids=response.delivered_chunk_ids,
        out_of_scope_chunks=sum(item.patient_id != question.patient_id or item.dataset_id != dataset_id
                                for item in response.evidence),
        search_seconds=search_seconds,
    )


def evaluate(questions: Iterable[EvalQuestion], *, search: Search, k: int) -> list[QuestionResult]:
    return [evaluate_question(question, search=search, k=k) for question in questions]


def run_config(response: SearchResponse, *, k: int, questions: int) -> dict[str, object]:
    """What a run measured, read from the backend so it cannot disagree with what actually ran."""
    return {
        "k": k,
        "dataset_id": response.query_metadata.dataset_id,
        "embedding_model_id": response.query_metadata.embedding_model_id,
        "context_char_budget": response.context_char_budget,
        "questions": questions,
    }


def _means(scores: list[QuestionScores], stage: str) -> dict[str, float]:
    return {f"{stage}.{metric}": statistics.fmean(getattr(s, metric) for s in scores) for metric in METRICS}


def summarize(results: list[QuestionResult]) -> dict[str, dict[str, float]]:
    """Mean of every metric, found and delivered, over all questions and per question type."""
    if not results:
        return {}
    groups: dict[str, list[QuestionResult]] = {"all": results}
    for result in results:
        groups.setdefault(result.question_type, []).append(result)

    summary: dict[str, dict[str, float]] = {}
    for name, members in groups.items():
        row: dict[str, float] = {"n": len(members)}
        row |= _means([m.found for m in members], "found")
        row |= _means([m.delivered for m in members], "delivered")
        summary[name] = row

    seconds = sorted(r.search_seconds for r in results)
    summary["all"] |= {
        "search_seconds.p50": statistics.median(seconds),
        "search_seconds.p95": seconds[min(len(seconds) - 1, round(0.95 * (len(seconds) - 1)))],
        "out_of_scope_chunks": sum(r.out_of_scope_chunks for r in results),
    }
    return summary
