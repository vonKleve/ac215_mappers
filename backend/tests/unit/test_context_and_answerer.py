from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.context import ContextBuilder
from domains.retrieval.models import EvidenceItem


def evidence(
    evidence_id: str,
    chunk_id: str,
    text: str,
    *,
    score: float = 0.9,
) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=evidence_id,
        patient_id="patient-a",
        resource_type="Observation",
        resource_id=evidence_id,
        chunk_id=chunk_id,
        text=text,
        source_reference=f"Observation/{evidence_id}",
        similarity_score=score,
        dataset_id="test-ds",
        index_version="v0",
    )


def test_context_keeps_first_chunk_occurrence_in_ranked_order() -> None:
    first = evidence("e1", "same-chunk", "First ranked text")
    duplicate = evidence("e2", "same-chunk", "Duplicate text", score=0.8)
    second = evidence("e3", "new-chunk", "Second unique text", score=0.7)

    result = ContextBuilder(max_characters=100).build([first, duplicate, second])

    assert result == [first, second]


def test_context_never_returns_a_partial_item_when_budget_is_exceeded() -> None:
    first = evidence("e1", "chunk-1", "12345")
    too_large = evidence("e2", "chunk-2", "678901")

    result = ContextBuilder(max_characters=10).build([first, too_large])

    assert result == [first]
    assert result[0].text == "12345"


def test_context_returns_empty_when_first_item_exceeds_budget() -> None:
    result = ContextBuilder(max_characters=4).build(
        [evidence("e1", "chunk-1", "12345")]
    )

    assert result == []


def test_context_skips_an_item_over_budget_but_keeps_smaller_ones_after_it() -> None:
    first = evidence("e1", "chunk-1", "12345")
    long_history = evidence("e2", "chunk-2", "x" * 50)
    small = evidence("e3", "chunk-3", "678")

    result = ContextBuilder(max_characters=10).build([first, long_history, small])

    assert result == [first, small]


def test_extractive_answer_has_one_citation_per_evidence_bullet() -> None:
    items = [
        evidence("e1", "chunk-1", "Blood pressure was 120/80 mmHg."),
        evidence("e2", "chunk-2", "Heart rate was 72 beats per minute."),
    ]

    answer = ExtractiveDraftAnswerer().answer("Summarize the vital signs", items)

    assert answer.splitlines() == [
        "Based on the indexed record:",
        "- Blood pressure was 120/80 mmHg. [e1]",
        "- Heart rate was 72 beats per minute. [e2]",
    ]
