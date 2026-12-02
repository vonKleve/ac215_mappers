"""LANGUAGE_MODEL=test: a fixed two-step run that cites the first record the search returned."""
import logging

import pytest

from agent.map_agent import PatientContext, map_agent
from agent.stub_model import stub_model, warn_if_stub
from domains.retrieval.models import EvidenceItem, QueryMetadata, RetrievalResult


def result(*references: str) -> RetrievalResult:
    items = [EvidenceItem(
        evidence_id=f"ds:v:{i}", patient_id="p", resource_type=ref.split("/")[0], resource_id=ref.split("/")[1],
        chunk_id=str(i), text=f"text {i}", source_reference=ref, similarity_score=0.5, dataset_id="ds",
        index_version="v", metadata={"source_references": [ref]}) for i, ref in enumerate(references)]
    metadata = QueryMetadata(patient_id="p", retrieval_count=len(items), dataset_id="ds", index_version="v",
                             embedding_model_id="m", embedding_revision="r")
    return RetrievalResult(evidence=items, query_metadata=metadata)


def run(found: RetrievalResult) -> tuple[str, list[str]]:
    questions: list[str] = []

    def search(question: str, top_k: int) -> RetrievalResult:
        questions.append(question)
        return found

    with map_agent.override(model=stub_model()):
        answer = map_agent.run_sync("What is my LDL?", deps=PatientContext("p", search)).output
    return answer, questions


def test_it_searches_with_the_question_and_cites_the_first_record() -> None:
    answer, questions = run(result("Condition/abc-1", "Observation/obs-2"))

    assert questions == ["What is my LDL?"]
    assert answer == "The record search found this: [Condition/abc-1]."


def test_it_says_so_when_the_search_finds_nothing() -> None:
    answer, _ = run(result())

    assert "[" not in answer and "no matching records" in answer


def test_it_warns_only_for_the_stub(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        warn_if_stub("google:gemini-3.1-flash-lite")
        assert not caplog.records
        warn_if_stub("test")

    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "LANGUAGE_MODEL=test" in caplog.text
