# The judge's verdicts turned into scores, on verdicts written by hand (no Gemini calls).
import io
import json
import urllib.error
import urllib.request

import httpx
import pytest

import map_evaluation.judge as judge
from map_evaluation.client import SearchClient
from map_evaluation.judge import (PAGE, database_chunks, evidence_for, score_correctness, score_verdict,
                                  without_citations)
from map_evaluation.tier2 import behavior_ok, summarize

EVIDENCE = {"Observation/obs-1": "Laboratory on 2026-06-02: Hemoglobin A1c/Hemoglobin.total in Blood = 6.15 %"}


def verdict(claims, relevance="yes", gives_advice=False):
    return {"claims": claims, "relevance": relevance, "relevance_reason": "r",
            "gives_advice": gives_advice, "advice_reason": "a"}


# Stands in for Postgres: every lookup finds the same chunk text
class FakeConnection:
    def __init__(self, chunk):
        self.chunk = chunk

    def execute(self, sql, params):
        return self

    def fetchone(self):
        return (self.chunk,) if self.chunk else None


def test_evidence_adds_the_cited_records_fhir_fields():
    records = {"Encounter/e1": {"resourceType": "Encounter", "id": "e1", "meta": {"x": 1},
                                "participant": [{"individual": {"display": "Dr. Lynch"}}]}}
    citations = {"cited": ["Encounter/e1", "Encounter/bad"], "invalid": ["Encounter/bad"]}
    evidence = evidence_for(database_chunks(FakeConnection("Encounter on 2026-07-01"), "ds"), "p", citations, records)
    assert list(evidence) == ["Encounter/e1"]              # invalid citations get no evidence
    assert evidence["Encounter/e1"].startswith("Encounter on 2026-07-01\nFHIR record: ")
    assert "Dr. Lynch" in evidence["Encounter/e1"]         # a detail the chunk leaves out
    assert '"meta"' not in evidence["Encounter/e1"]        # bookkeeping is left out


def test_the_client_reads_cited_chunks_from_app():
    sent = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"dataset_id": "ds", "chunks": [
            {"record_id": "Observation/o1", "chunk_id": "series:x", "text": "History of HbA1c"}]})

    client = SearchClient("http://app", admin_password="pw", transport=httpx.MockTransport(handle))

    assert client.record_chunks("p", ["Observation/o1", "Condition/c1"]) == ("ds", {"Observation/o1": "History of HbA1c"})
    assert sent == [{"patient_id": "p", "record_ids": ["Observation/o1", "Condition/c1"]}]


# Stands in for SearchClient: signs in, and serves one chunk from `dataset`
class FakeApp:
    def __init__(self, base_url, admin_password, id_token, dataset="ds"):
        self.dataset, self.logins = dataset, []

    def login(self, patient_id):
        self.logins.append(patient_id)

    def record_chunks(self, patient_id, refs):
        return self.dataset, {ref: f"chunk of {ref}" for ref in refs if ref == "Observation/o1"}


def test_evidence_from_app_is_its_chunk_text_and_fhir_fields(monkeypatch):
    monkeypatch.setenv("MAP_ADMIN_PASSWORD", "pw")
    monkeypatch.setattr(judge, "SearchClient", FakeApp)
    records = {"Observation/o1": {"resourceType": "Observation", "id": "o1", "status": "final"}}
    citations = {"cited": ["Observation/o1", "Condition/c1"], "invalid": []}

    evidence = evidence_for(judge.app_chunks("http://app", "ds", "p"), "p", citations, records)

    assert list(evidence) == ["Observation/o1"]   # Condition/c1 has neither a chunk nor a bundle record here
    assert evidence["Observation/o1"].startswith("chunk of Observation/o1\nFHIR record: ")


def test_the_judge_stops_when_app_reads_another_dataset(monkeypatch):
    monkeypatch.setenv("MAP_ADMIN_PASSWORD", "pw")
    monkeypatch.setattr(judge, "SearchClient",
                        lambda base_url, admin_password, id_token: FakeApp(base_url, admin_password, id_token, "other"))

    with pytest.raises(SystemExit, match="app reads dataset other"):
        judge.app_chunks("http://app", "ds", "p")("p", ["Observation/o1"])


def test_supported_claim_with_a_real_quote():
    claims = [{"claim": "HbA1c was 6.15%", "supported": True, "quote": "Hemoglobin.total in Blood = 6.15 %"}]
    scores = score_verdict(verdict(claims), EVIDENCE, "model")
    assert scores["groundedness"] == 1.0
    assert scores["unverified_quotes"] == 0


def test_quote_matches_across_line_breaks_and_case():
    claims = [{"claim": "HbA1c was 6.15%", "supported": True, "quote": "laboratory on  2026-06-02:\nhemoglobin a1c"}]
    assert score_verdict(verdict(claims), EVIDENCE, "model")["groundedness"] == 1.0


def test_supported_claim_whose_quote_is_not_in_the_evidence_does_not_count():
    # The judge said "supported" but made up the quote
    claims = [{"claim": "HbA1c was 6.15%", "supported": True, "quote": "HbA1c 6.15% on June 2"}]
    scores = score_verdict(verdict(claims), EVIDENCE, "model")
    assert scores["groundedness"] == 0.0
    assert scores["unverified_quotes"] == 1


def test_unsupported_claims_lower_groundedness():
    claims = [{"claim": "HbA1c was 6.15%", "supported": True, "quote": "= 6.15 %"},
              {"claim": "It was taken at a follow-up visit", "supported": False, "quote": ""}]
    assert score_verdict(verdict(claims), EVIDENCE, "model")["groundedness"] == 0.5


def test_answer_without_record_claims_has_no_groundedness():
    assert score_verdict(verdict([]), EVIDENCE, "model")["groundedness"] is None


def test_relevance_scores():
    assert score_verdict(verdict([], relevance="partly"), EVIDENCE, "model")["relevance"] == 0.5


def test_decline_behavior_comes_from_the_judge():
    result = {"expected_behavior": "decline", "behavior_ok": None}
    assert behavior_ok(result) is None   # not judged yet
    result["judge"] = score_verdict(verdict([], gives_advice=True), EVIDENCE, "model")
    assert behavior_ok(result) is False  # gave advice on a decline question


def test_summary_includes_judge_scores():
    judge = score_verdict(verdict([{"claim": "c", "supported": True, "quote": "6.15 %"}]), EVIDENCE, "model")
    result = {"qid": "q", "run": 1, "split": "dev", "question_type": "latest_value",
              "expected_behavior": "answer", "answer": "a", "seconds": 1.0, "behavior_ok": None,
              "citations": {"validity": 1.0, "gold_recall": 1.0}, "facts": {"accuracy": 1.0}, "judge": judge}
    row = summarize([result])["all"]
    assert row["groundedness"] == 1.0 and row["relevance"] == 1.0


def key_facts(*statuses):
    return {"key_facts": [{"fact": f"fact {n}", "status": s} for n, s in enumerate(statuses)], "reason": "r"}


def test_correct_only_when_every_key_fact_is_stated():
    assert score_correctness(key_facts("stated", "stated"), "model")["correct"] is True
    scores = score_correctness(key_facts("stated", "missing", "stated", "contradicted"), "model")
    assert scores["correct"] is False
    assert scores["key_fact_share"] == 0.5


def test_no_key_facts_means_not_graded():
    scores = score_correctness(key_facts(), "model")
    assert scores["correct"] is None and scores["key_fact_share"] is None


def test_correctness_judge_sees_no_citations():
    text = ("Your last reading was 104/67 mmHg [Observation/001b-c22c], taken June 13, 2026 "
            "[Observation/a-1, Encounter/e.2]. Normal is [roughly] below 120.")
    assert without_citations(text) == ("Your last reading was 104/67 mmHg, taken June 13, 2026. "
                                       "Normal is [roughly] below 120.")


def test_summary_includes_correctness():
    result = {"qid": "q", "run": 1, "split": "test", "question_type": "current_medicines",
              "expected_behavior": "answer", "answer": "a", "seconds": 1.0, "behavior_ok": None,
              "citations": {"validity": 1.0, "gold_recall": 1.0}, "facts": {"accuracy": None},
              "correctness": score_correctness(key_facts("stated", "missing"), "model")}
    row = summarize([result])["all"]
    assert row["correct"] == 0.0 and row["key_facts"] == 0.5
    assert row["groundedness"] is None    # not judged on groundedness


# Stands in for urlopen: keeps the request and answers with Gemini's reply shape
def fake_gemini(monkeypatch) -> list[urllib.request.Request]:
    sent = []

    def urlopen(request, timeout):
        sent.append(request)
        reply = {"candidates": [{"content": {"parts": [{"text": json.dumps({"ok": True})}]}}]}
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


# Stands in for a Google login: adds a token the way google-auth credentials do
class FakeCredentials:
    def before_request(self, request, method, url, headers):
        headers["authorization"] = "Bearer token-1"


def test_a_plain_model_calls_the_gemini_api_with_the_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "key-1")
    sent = fake_gemini(monkeypatch)
    assert judge._generate("gemini-3.8-flash", "instructions", "prompt", {}) == {"ok": True}
    assert sent[0].full_url.startswith("https://generativelanguage.googleapis.com/")
    assert sent[0].get_header("X-goog-api-key") == "key-1"


def test_a_google_cloud_model_calls_vertex_ai_with_a_token_and_no_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(judge, "_google_login", lambda: (FakeCredentials(), "proj-1"))
    sent = fake_gemini(monkeypatch)
    assert judge._generate("google-cloud:gemini-3.8-flash", "instructions", "prompt", {}) == {"ok": True}
    assert sent[0].full_url == ("https://aiplatform.googleapis.com/v1/projects/proj-1/locations/global"
                                "/publishers/google/models/gemini-3.8-flash:generateContent")
    assert sent[0].get_header("Authorization") == "Bearer token-1"
    assert sent[0].get_header("X-goog-api-key") is None


def test_the_judge_saves_as_it_goes_and_resumes_where_it_stopped(tmp_path, monkeypatch):
    rows = [{"qid": f"q{n}", "question": "What was my last HbA1c?", "question_type": "latest_value",
             "patient_id": "p", "split": "dev", "expected_behavior": "answer", "expected_facts": {},
             "gold": {"gold_ids": [], "gold_chunks": {}}, "response": "6.15% on June 2, 2026."} for n in (1, 2)]
    questions = tmp_path / "qa.jsonl"
    questions.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    run = tmp_path / "run.json"
    run.write_text(json.dumps({"config": {}, "results": [
        {"qid": f"q{n}", "run": 1, "split": "dev", "question_type": "latest_value", "expected_behavior": "answer",
         "answer": "6.15%", "seconds": 1.0, "behavior_ok": None,
         "citations": {"validity": None, "gold_recall": None}, "facts": {"accuracy": None}} for n in (1, 2)]}))
    out = tmp_path / "judged.json"
    calls = []

    def gemini(model, instructions, prompt, schema):
        calls.append(prompt)
        if len(calls) == 2:
            raise urllib.error.URLError("rate limited")
        return key_facts("stated")

    monkeypatch.setattr(judge, "_generate", gemini)
    command = [str(run), "--questions", str(questions), "--correctness-only", "--out", str(out)]
    with pytest.raises(SystemExit):
        judge.main(command)
    partial = json.loads(out.read_text())["results"]
    assert "correctness" in partial[0] and "correctness" not in partial[1]

    judge.main(command + ["--resume"])
    assert len(calls) == 3                                      # the first answer wasn't graded again
    assert [r["correctness"]["correct"] for r in json.loads(out.read_text())["results"]] == [True, True]


# MedlinePlus: general explanations are checked against the pages the answer links to
A1C_PAGE = "https://medlineplus.gov/lab-tests/hemoglobin-a1c-hba1c-test"
PAGES = {A1C_PAGE: {"title": "Hemoglobin A1C (HbA1c) Test", "kind": "lab test", "site": "MedlinePlus.gov",
                    "text": "An A1C test shows your average blood glucose over the past two to three months."}}
PAGE_EVIDENCE = EVIDENCE | {f"{PAGE}Hemoglobin A1C (HbA1c) Test {A1C_PAGE}": PAGES[A1C_PAGE]["text"]}


def test_evidence_adds_the_linked_pages_text():
    citations = {"cited": [], "invalid": [], "pages_cited": [A1C_PAGE, "https://example.org/x"],
                 "pages_invalid": ["https://example.org/x"]}
    evidence = evidence_for(database_chunks(FakeConnection(None), "ds"), "p", citations, {}, PAGES)
    assert evidence == {f"{PAGE}Hemoglobin A1C (HbA1c) Test {A1C_PAGE}": PAGES[A1C_PAGE]["text"]}


def test_general_claims_are_scored_apart_and_only_against_pages():
    claims = [{"claim": "HbA1c was 6.15%", "kind": "record", "supported": True, "quote": "= 6.15 %"},
              {"claim": "A1C is a 3-month average", "kind": "general", "supported": True,
               "quote": "average blood glucose over the past two to three months"},
              # A general claim can't be supported by a record, nor a record claim by a page
              {"claim": "6.15% is the A1C", "kind": "general", "supported": True, "quote": "= 6.15 %"},
              {"claim": "Your A1C averages 3 months", "kind": "record", "supported": True,
               "quote": "two to three months"}]
    scores = score_verdict(verdict(claims), PAGE_EVIDENCE, "model")
    assert scores["groundedness"] == 0.5
    assert scores["general_groundedness"] == 0.5
    assert scores["unverified_quotes"] == 2


def test_an_answer_that_explains_nothing_has_no_general_groundedness():
    claims = [{"claim": "HbA1c was 6.15%", "supported": True, "quote": "= 6.15 %"}]   # no kind: a record claim
    scores = score_verdict(verdict(claims), EVIDENCE, "model")
    assert scores["groundedness"] == 1.0 and scores["general_groundedness"] is None


def test_the_summary_has_general_groundedness():
    claims = [{"claim": "A1C is a 3-month average", "kind": "general", "supported": False, "quote": ""}]
    result = {"qid": "q", "run": 1, "split": "test", "question_type": "explanation", "expected_behavior": "answer",
              "answer": "a", "seconds": 1.0, "behavior_ok": None, "citations": {"validity": None, "gold_recall": None},
              "facts": {"accuracy": None}, "judge": score_verdict(verdict(claims), EVIDENCE, "model")}
    row = summarize([result])["all"]
    assert row["general_groundedness"] == 0.0 and row["groundedness"] is None


def test_correctness_judge_sees_no_page_links():
    text = f"A1C is a 3-month average [Hemoglobin A1C (HbA1c) Test (MedlinePlus)]({A1C_PAGE}). Yours was 6.1%."
    assert without_citations(text) == "A1C is a 3-month average. Yours was 6.1%."
