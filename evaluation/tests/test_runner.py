"""Tier 1 runner with a fake backend: found vs delivered, scope check, summary, question loading."""
import json
from pathlib import Path

import httpx
import pytest

from map_evaluation.cli import main
from map_evaluation.client import SearchClient, admin_password_from_env, SearchedChunk, SearchMetadata, SearchResponse
from map_evaluation.models import EvalQuestion, RetrievalGold
from map_evaluation.runner import evaluate, evaluate_question, load_questions, ranked_chunks, run_config, summarize

LDL = [f"ldl-{i}" for i in range(3)]


def item(chunk_id: str, source_ids: list[str], *, patient_id: str = "patient-a",
         dataset_id: str = "test-ds") -> SearchedChunk:
    return SearchedChunk(chunk_id=chunk_id, patient_id=patient_id, dataset_id=dataset_id,
                         resource_id=source_ids[0], metadata={"source_ids": source_ids})


def response(evidence: list[SearchedChunk], delivered: list[str] | None = None) -> SearchResponse:
    return SearchResponse(
        evidence=evidence,
        delivered_chunk_ids=[e.chunk_id for e in evidence] if delivered is None else delivered,
        context_char_budget=20000,
        query_metadata=SearchMetadata(dataset_id="test-ds", embedding_model_id="test-model"),
    )


def question(qid: str = "q1", question_type: str = "trend") -> EvalQuestion:
    return EvalQuestion(
        qid=qid, question="How has my LDL changed?", question_type=question_type,
        patient_id="patient-a", split="dev",
        gold=RetrievalGold(gold_ids=frozenset(LDL),
                           gold_chunks={"series:ldl": frozenset(LDL)} | {i: frozenset([i]) for i in LDL}),
    )


class FakeSearch:
    def __init__(self, result: SearchResponse) -> None:
        self.result = result
        self.calls: list[tuple[str, str, int]] = []

    def __call__(self, text: str, patient_id: str, k: int) -> SearchResponse:
        self.calls.append((text, patient_id, k))
        return self.result


def test_found_is_scored_before_the_context_builder_and_delivered_after() -> None:
    # The history chunk is found first but did not fit the budget, so the model never sees it
    search = FakeSearch(response([item("series:ldl", LDL), item("ldl-0", ["ldl-0"])], delivered=["ldl-0"]))

    result = evaluate_question(question(), search=search, k=8)

    assert result.found.recall == 1.0
    assert result.delivered.recall == pytest.approx(1 / 3)
    assert result.found_chunk_ids == ["series:ldl", "ldl-0"]
    assert result.delivered_chunk_ids == ["ldl-0"]


def test_question_is_sent_as_written_with_its_patient_and_k() -> None:
    search = FakeSearch(response([]))

    evaluate_question(question(), search=search, k=5)

    assert search.calls == [("How has my LDL changed?", "patient-a", 5)]


def test_chunks_from_another_patient_or_dataset_are_counted() -> None:
    search = FakeSearch(response([item("ldl-0", ["ldl-0"]), item("b", ["b"], patient_id="patient-b"),
                                  item("c", ["c"], dataset_id="other-ds")]))

    assert evaluate_question(question(), search=search, k=8).out_of_scope_chunks == 2


def test_search_time_comes_from_the_clock() -> None:
    ticks = iter([10.0, 10.25])

    result = evaluate_question(question(), search=FakeSearch(response([])), k=8, clock=lambda: next(ticks))

    assert result.search_seconds == 0.25


def test_chunk_without_source_ids_holds_its_own_record() -> None:
    evidence = item("ldl-0", ["ldl-0"]).model_copy(update={"metadata": {}})

    assert ranked_chunks([evidence])[0].source_ids == frozenset(["ldl-0"])


def test_source_ids_with_a_resource_type_match_bare_gold_ids() -> None:
    assert ranked_chunks([item("ldl-0", ["Observation/ldl-0"])])[0].source_ids == frozenset(["ldl-0"])


def test_summary_averages_overall_and_per_question_type() -> None:
    results = evaluate([question("q1", "trend")], search=FakeSearch(response([item("series:ldl", LDL)])), k=8)
    results += evaluate([question("q2", "latest_value")], search=FakeSearch(response([])), k=8)

    summary = summarize(results)

    assert summary["all"]["n"] == 2
    assert summary["all"]["found.recall"] == 0.5
    assert summary["trend"]["found.recall"] == 1.0
    assert summary["latest_value"]["found.hit"] == 0.0
    assert summary["all"]["out_of_scope_chunks"] == 0
    assert set(summary) == {"all", "trend", "latest_value"}


def test_summary_of_no_results_is_empty() -> None:
    assert summarize([]) == {}


def test_run_config_records_what_the_backend_used() -> None:
    assert run_config(response([]), k=8, questions=5) == {
        "k": 8, "dataset_id": "test-ds", "embedding_model_id": "test-model",
        "context_char_budget": 20000, "questions": 5,
    }


def test_questions_load_from_jsonl_and_filter_by_split(tmp_path: Path) -> None:
    dev = question("q1")
    test = question("q2").model_copy(update={"split": "test"})
    path = tmp_path / "questions.jsonl"
    path.write_text(dev.model_dump_json() + "\n\n" + test.model_dump_json() + "\n", encoding="utf-8")

    assert load_questions(path) == [dev, test]
    assert load_questions(path, split="dev") == [dev]


def backend_transport(status_code: int = 200) -> tuple[httpx.MockTransport, list[dict[str, object]]]:
    requests: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/rag/search"
        requests.append(json.loads(request.content))
        return httpx.Response(status_code, json=response([item("series:ldl", LDL)]).model_dump())

    return httpx.MockTransport(handle), requests


def test_client_posts_the_search_request_and_parses_the_response() -> None:
    transport, requests = backend_transport()

    result = SearchClient("http://backend", admin_password="pw", transport=transport).search("LDL?", "patient-a", 8)

    assert requests == [{"prompt": "LDL?", "patient_id": "patient-a", "top_k": 8}]
    assert result.evidence[0].chunk_id == "series:ldl"
    assert result.context_char_budget == 20000


def test_client_sends_the_id_token_only_when_given_one() -> None:
    seen: list[str | None] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200, json=response([]).model_dump())

    transport = httpx.MockTransport(handle)
    SearchClient("http://backend", admin_password="pw", id_token="token", transport=transport).search("LDL?", "patient-a", 8)
    SearchClient("http://backend", admin_password="pw", transport=transport).search("LDL?", "patient-a", 8)

    assert seen == ["Bearer token", None]


def test_client_logs_in_as_admin_and_sends_the_session_on_each_search() -> None:
    calls: list[tuple[str, object, str | None]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, json.loads(request.content), request.headers.get("X-MAP-Session")))
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(200, json={"token": "session-token"})
        return httpx.Response(200, json=response([]).model_dump())

    client = SearchClient("http://backend", admin_password="admin-pw", transport=httpx.MockTransport(handle))
    client.login("patient-a")
    client.search("LDL?", "patient-b", 8)

    assert calls == [
        ("/api/v1/auth/login", {"role": "admin", "patient_id": "patient-a", "password": "admin-pw"}, None),
        ("/api/v1/rag/search", {"prompt": "LDL?", "patient_id": "patient-b", "top_k": 8}, "session-token"),
    ]


def test_client_raises_when_the_login_fails() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "No such patient."})

    with pytest.raises(httpx.HTTPStatusError):
        SearchClient("http://backend", admin_password="pw", transport=httpx.MockTransport(handle)).login("nobody")


def test_client_raises_when_the_backend_fails() -> None:
    transport, _ = backend_transport(status_code=503)

    with pytest.raises(httpx.HTTPStatusError):
        SearchClient("http://backend", admin_password="pw", transport=transport).search("LDL?", "patient-a", 8)


def test_cli_rejects_a_split_with_no_questions(tmp_path: Path) -> None:
    path = tmp_path / "questions.jsonl"
    path.write_text(question().model_dump_json() + "\n", encoding="utf-8")

    with pytest.raises(SystemExit):
        main([str(path), "--split", "test"])


def test_cli_stops_with_a_clear_message_when_the_admin_password_is_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAP_ADMIN_PASSWORD", raising=False)

    with pytest.raises(SystemExit, match="MAP_ADMIN_PASSWORD"):
        admin_password_from_env()
