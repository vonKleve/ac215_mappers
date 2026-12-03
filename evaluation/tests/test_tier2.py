# Tier 2 runner with a fake MAP client, so no backend is needed.
import json
import urllib.error

import httpx
import pytest

import map_evaluation.tier2 as tier2
from map_evaluation.client import SearchClient
from map_evaluation.tier2 import (FHIR_DIR, ROOT, EmptyIndex, backend_index, evaluate, fhir_dir_for, rescore,
                                  summarize)

PATIENT = "patient-1"
QUESTIONS = [
    {"qid": "p-hba1c", "question": "What was my last HbA1c?", "question_type": "latest_value",
     "patient_id": PATIENT, "split": "dev", "expected_behavior": "answer",
     "expected_facts": {"value": 6.15, "unit": "%", "date": "2026-06-02"},
     "gold": {"gold_ids": ["obs-1"], "gold_chunks": {"obs-1": ["obs-1"]}}},
    {"qid": "p-allergies", "question": "What am I allergic to?", "question_type": "not_in_record",
     "patient_id": PATIENT, "split": "dev", "expected_behavior": "not_in_record",
     "expected_facts": {}, "gold": {"gold_ids": [], "gold_chunks": {}}},
]
ANSWERS = {
    "What was my last HbA1c?": "Your HbA1c was 6.15% on June 2, 2026 [Observation/obs-1].",
    "What am I allergic to?": "You have no known allergies.",
}


class FakeClient:
    def __init__(self, fail_first: bool = False) -> None:
        self.calls = 0
        self.fail_first = fail_first

    def login(self, patient_id: str) -> str:
        return "session"

    def ask(self, session: str, question: str) -> str:
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise urllib.error.URLError("connection refused")
        return ANSWERS[question]


def write_bundle(tmp_path):
    bundle = {"entry": [{"resource": {"resourceType": "Observation", "id": "obs-1"}}]}
    (tmp_path / f"{PATIENT}.json").write_text(json.dumps(bundle), encoding="utf-8")


def test_each_question_is_asked_runs_times(tmp_path):
    write_bundle(tmp_path)
    client = FakeClient()
    results = evaluate(QUESTIONS, client, runs=3, fhir_dir=tmp_path)
    assert client.calls == 6
    assert [r["run"] for r in results if r["qid"] == "p-hba1c"] == [1, 2, 3]


def test_scores_answers_in_code(tmp_path):
    write_bundle(tmp_path)
    summary = summarize(evaluate(QUESTIONS, FakeClient(), runs=1, fhir_dir=tmp_path))
    assert summary["behavior:answer"]["fact_accuracy"] == 1.0
    assert summary["behavior:answer"]["citation_validity"] == 1.0
    assert summary["behavior:answer"]["gold_recall"] == 1.0
    assert summary["behavior:not_in_record"]["behavior_ok"] == 1.0
    # Behavior is only checked in code for not_in_record questions
    assert summary["behavior:answer"]["behavior_ok"] is None
    assert summary["type:latest_value"]["answers"] == 1


def test_rescore_uses_saved_answers(tmp_path):
    write_bundle(tmp_path)
    results = evaluate(QUESTIONS, FakeClient(), runs=1, fhir_dir=tmp_path)
    # Pretend an older check scored the answer wrong; rescoring fixes it without asking again
    results[0]["facts"] = {"checked": {"value": False}, "accuracy": 0.0, "missing": ["value"]}
    assert rescore(results, QUESTIONS, tmp_path)[0]["facts"]["accuracy"] == 1.0


def test_a_failed_call_is_kept_and_the_run_goes_on(tmp_path):
    write_bundle(tmp_path)
    results = evaluate(QUESTIONS, FakeClient(fail_first=True), runs=1, fhir_dir=tmp_path)
    assert "error" in results[0] and "answer" in results[1]
    assert summarize(results)["all"]["errors"] == 1


def test_fhir_dir_comes_from_the_questions_dataset(tmp_path):
    synthetic = {"dataset": "synthea-boston-1k"}
    assert fhir_dir_for(synthetic) == ROOT / "data/raw/synthea-boston-1k/fhir"
    assert fhir_dir_for({}) == FHIR_DIR                   # EV-1 rows name no dataset
    assert fhir_dir_for(synthetic, tmp_path) == tmp_path  # --fhir-dir overrides


def search_client(evidence: list[dict]) -> SearchClient:
    """A backend whose index searches in synthea-boston-1k-test and finds `evidence`."""
    def backend(request):
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(200, json={"token": "t"})
        return httpx.Response(200, json={
            "evidence": evidence, "delivered_chunk_ids": [],
            "query_metadata": {"dataset_id": "synthea-boston-1k-test",
                               "embedding_model_id": "sentence-transformers/all-MiniLM-L6-v2"}})
    return SearchClient("http://backend", admin_password="pw", transport=httpx.MockTransport(backend))


def test_backend_reports_its_dataset_and_embedder():
    chunk = {"chunk_id": "c1", "patient_id": QUESTIONS[0]["patient_id"],
             "dataset_id": "synthea-boston-1k-test", "resource_id": "Condition/1"}
    assert backend_index(search_client([chunk]), QUESTIONS[0]) == {
        "dataset": "synthea-boston-1k-test", "embedder": "sentence-transformers/all-MiniLM-L6-v2"}


def test_a_backend_that_finds_nothing_for_the_patient_stops_the_run():
    # The app searched another dataset than the patient's: MAP would never search successfully
    with pytest.raises(EmptyIndex, match="RAG_DATASET_ID"):
        backend_index(search_client([]), QUESTIONS[0])


def test_resume_asks_only_the_answers_that_are_missing_or_failed(tmp_path):
    write_bundle(tmp_path)
    first = evaluate(QUESTIONS, FakeClient(fail_first=True), runs=1, fhir_dir=tmp_path)
    kept = {(r["qid"], r["run"]): r for r in first if "answer" in r}
    client = FakeClient()
    results = evaluate(QUESTIONS, client, runs=1, fhir_dir=tmp_path, done=kept)
    assert client.calls == 1                                    # only the failed one
    assert [r["qid"] for r in results] == [q["qid"] for q in QUESTIONS]
    assert all("answer" in r for r in results)


def test_a_failed_answer_is_asked_again(tmp_path, monkeypatch):
    monkeypatch.setattr(tier2, "RETRY_WAITS", (0,))
    write_bundle(tmp_path)
    result = evaluate(QUESTIONS[:1], FakeClient(fail_first=True), runs=1, fhir_dir=tmp_path, retries=1)[0]
    assert "answer" in result and result["tries"] == 2


def test_progress_is_saved_after_each_question(tmp_path):
    write_bundle(tmp_path)
    saved = []
    evaluate(QUESTIONS, FakeClient(), runs=2, fhir_dir=tmp_path, save=lambda results: saved.append(len(results)))
    assert saved == [2, 4]


def test_patient_login_sends_the_demo_password_from_the_environment(monkeypatch):
    sent = []
    client = tier2.MapClient("http://backend")
    monkeypatch.setattr(client, "_post", lambda path, body, session=None: sent.append((path, body)) or {"token": "t"})
    monkeypatch.setenv("MAP_PATIENT_PASSWORD", "demo-pw")

    assert client.login("p1") == "t"
    assert sent == [("/api/v1/auth/login", {"role": "patient", "patient_id": "p1", "password": "demo-pw"})]


def test_patient_login_stops_when_the_demo_password_is_not_set(monkeypatch):
    monkeypatch.delenv("MAP_PATIENT_PASSWORD", raising=False)

    with pytest.raises(SystemExit, match="MAP_PATIENT_PASSWORD"):
        tier2.MapClient("http://backend").login("p1")


def test_a_medlineplus_link_is_scored_with_the_records(tmp_path):
    write_bundle(tmp_path)
    question = QUESTIONS[0]
    answer = ("A1C shows your average blood sugar [Hemoglobin A1C (HbA1c) Test (MedlinePlus)]"
              "(https://medlineplus.gov/lab-tests/hemoglobin-a1c-hba1c-test). Yours was 6.15% [Observation/obs-1].")
    scores = tier2.score_answer(question, answer, frozenset({"Observation/obs-1"}))["citations"]
    assert scores["pages_cited"] == ["https://medlineplus.gov/lab-tests/hemoglobin-a1c-hba1c-test"]
    assert scores["pages_invalid"] == [] and scores["validity"] == 1.0
