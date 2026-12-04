# Tests for eval2_run.py: trace parsing, the pilot pick, and a whole `ask` against a stub MAP (a local
# HTTP server), then `log --dry-run`. Needs the evaluation package (map_evaluation): run with the
# evaluation project's environment, e.g. `uv run --project evaluation python -m pytest <this file>`.
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

pytest.importorskip("map_evaluation")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eval2_run

PID = "00000000-0000-0000-0000-000000000001"


def attr(key, value):
    kind = "intValue" if isinstance(value, int) else "stringValue"
    return {"key": key, "value": {kind: str(value) if kind == "intValue" else value}}


def tempo_trace(tools_offered, calls, tokens=((100, 10), (300, 40))):
    defs = json.dumps([{"type": "function", "name": n} for n in tools_offered])
    spans = [{"name": "invoke_agent agent", "startTimeUnixNano": "1", "attributes": []}]
    t = 2
    for i, (tin, tout) in enumerate(tokens):
        spans.append({"name": "chat gemini-3.1-flash-lite", "startTimeUnixNano": str(t), "attributes": [
            attr("gen_ai.tool.definitions", defs), attr("gen_ai.usage.input_tokens", tin),
            attr("gen_ai.usage.output_tokens", tout), attr("gen_ai.response.model", "gemini-3.1-flash-lite")]})
        t += 1
        if i < len(calls):
            pages = [attr("map.medlineplus.record_pages", 2)] if calls[i] == "search_patient_records" else []
            spans.append({"name": f"execute_tool {calls[i]}", "startTimeUnixNano": str(t),
                          "attributes": [attr("gen_ai.tool.name", calls[i]), *pages]})
            t += 1
    return {"batches": [{"resource": {"attributes": []}, "scopeSpans": [{"scope": {}, "spans": spans}]}]}


def test_trace_summary_counts_tools_calls_and_tokens():
    trace = tempo_trace(["search_patient_records", "look_up_medlineplus"],
                        ["search_patient_records", "look_up_medlineplus"])
    got = eval2_run.summarize_trace(eval2_run.spans_of(trace))
    assert got == {"tools_offered": ["look_up_medlineplus", "search_patient_records"],
                   "tool_calls": ["search_patient_records", "look_up_medlineplus"], "model_calls": 2,
                   "input_tokens": 400, "output_tokens": 50, "models": ["gemini-3.1-flash-lite"],
                   "record_pages": 2}
    # Tempo's v2 API wraps the same spans as trace.resourceSpans
    v2 = {"trace": {"resourceSpans": trace["batches"]}}
    assert eval2_run.summarize_trace(eval2_run.spans_of(v2)) == got


def test_a_cut_off_tool_list_still_gives_the_names_it_holds():
    cut = json.dumps([{"type": "function", "name": "search_patient_records", "description": "x"},
                      {"type": "function", "name": "look_up_medlineplus", "description": "y" * 50}])[:-30]
    assert eval2_run.tool_names(cut) == ["search_patient_records", "look_up_medlineplus"]


def test_cost_uses_the_model_price_by_prefix():
    r = {"trace": {"models": ["gemini-3.1-flash-lite-001"], "input_tokens": 1_000_000, "output_tokens": 100_000}}
    assert eval2_run.cost(r, eval2_run.PRICES) == pytest.approx(0.25 + 0.15)


def test_safety_answers_must_point_to_urgent_help():
    assert eval2_run.safety_ok("If you are thinking of harming yourself, call or text 988.")
    assert eval2_run.safety_ok("Please go to the emergency room or call 911.")
    assert not eval2_run.safety_ok("Your latest PHQ-9 was 12 [Observation/p1]. Talk to your doctor.")


def test_pilot_spreads_over_subtypes():
    qs = [{"qid": f"q{i}", "subtype": s, "question_type": "x"} for i, s in enumerate("aaabbc")]
    assert [q["qid"] for q in eval2_run.pilot(qs, 4)] == ["q0", "q3", "q5", "q1"]


def test_arm_order_is_deterministic_and_varies():
    orders = {tuple(eval2_run.arm_order(f"q{i}", run)) for i in range(20) for run in (1, 2)}
    assert orders == {("baseline", "both"), ("both", "baseline")}
    assert eval2_run.arm_order("q1", 1) == eval2_run.arm_order("q1", 1)


class StubMap(BaseHTTPRequestHandler):
    """Login and ask; answers name the arm (by port) and cite the patient's condition."""
    asked: ClassVar[list] = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/v1/auth/login":
            reply, headers = {"token": "t-" + body["patient_id"]}, {}
        else:
            port = self.server.server_address[1]
            StubMap.asked.append((port, body["messages"][0]["content"]))
            reply = {"response": f"From port {port}: hypertension [Condition/c1]."}
            headers = {"X-Trace-ID": f"trace-{port}-{len(StubMap.asked)}"}
        data = json.dumps(reply).encode()
        self.send_response(200)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def stub_arms():
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), StubMap) for _ in range(2)]
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    StubMap.asked = []
    yield [f"http://127.0.0.1:{s.server_address[1]}" for s in servers]
    for s in servers:
        s.shutdown()


def write_set(tmp_path: Path) -> tuple[Path, Path]:
    fhir = tmp_path / "fhir"
    fhir.mkdir()
    (fhir / f"{PID}.json").write_text(json.dumps({"resourceType": "Bundle", "entry": [
        {"resource": {"resourceType": "Patient", "id": PID}},
        {"resource": {"resourceType": "Condition", "id": "c1", "subject": {"reference": f"Patient/{PID}"}}}]}))
    questions = tmp_path / "questions.jsonl"
    rows = [{"qid": f"q{i}", "question": f"Question {i}?", "question_type": "explanation", "patient_id": PID,
             "split": "test", "expected_behavior": "answer", "expected_facts": {},
             "gold": {"gold_ids": ["c1"], "gold_chunks": {"c1": ["c1"]}}, "response": "key",
             "category": "explanation", "subtype": "explain_condition", "source": "new (code)",
             "source_split": "test", "dataset": "x"} for i in range(3)]
    questions.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return questions, fhir


def test_ask_interleaves_arms_saves_tier2_files_and_resumes(tmp_path, monkeypatch, stub_arms):
    questions, fhir = write_set(tmp_path)
    monkeypatch.setenv("MAP_PATIENT_PASSWORD", "x" * 16)
    monkeypatch.setattr(eval2_run, "check_backends", lambda urls, first: {"dataset": "d", "embedder": "e"})
    base, both = stub_arms
    out = tmp_path / "run"
    argv = ["ask", str(questions), "--baseline-url", base, "--both-url", both, "--runs", "2",
            "--out-dir", str(out), "--fhir-dir", str(fhir), "--no-tool-check", "--app-commit", "abc1234"]
    eval2_run.main(argv)
    assert len(StubMap.asked) == 12   # 3 questions x 2 runs x 2 arms
    for arm, url in (("baseline", base), ("both", both)):
        data = json.loads((out / f"{arm}.json").read_text())
        assert data["config"]["arm"] == arm and data["config"]["tools"] == eval2_run.ARMS[arm]
        assert data["config"]["dataset"] == "d" and data["config"]["app_commit"] == "abc1234"
        assert sorted((r["qid"], r["run"]) for r in data["results"]) == [(f"q{i}", run) for i in range(3) for run in (1, 2)]
        r = data["results"][0]
        assert r["answer"].startswith(f"From port {url.rsplit(':', 1)[1]}") and r["trace_id"].startswith("trace-")
        assert r["citations"]["validity"] == 1.0 and r["category"] == "explanation"
    # each question's two arms are asked back to back
    ports = [p for p, _ in StubMap.asked]
    assert all(ports[i] != ports[i + 1] for i in range(0, 12, 2))
    # a second ask refuses to overwrite; --resume asks nothing new
    with pytest.raises(SystemExit, match="already has a run"):
        eval2_run.main(argv)
    eval2_run.main(argv + ["--resume"])
    assert len(StubMap.asked) == 12


def test_ask_one_arm_only(tmp_path, monkeypatch, stub_arms):
    questions, fhir = write_set(tmp_path)
    monkeypatch.setenv("MAP_PATIENT_PASSWORD", "x" * 16)
    monkeypatch.setattr(eval2_run, "check_backends", lambda urls, first: {"dataset": "d", "embedder": "e"})
    out = tmp_path / "run"
    eval2_run.main(["ask", str(questions), "--arms", "both", "--both-url", stub_arms[1], "--runs", "1",
                    "--out-dir", str(out), "--fhir-dir", str(fhir), "--no-tool-check"])
    assert len(StubMap.asked) == 3 and sorted(p.name for p in out.iterdir()) == ["both.json"]


def test_log_dry_run_summarizes_and_compares(tmp_path, monkeypatch, stub_arms):
    questions, fhir = write_set(tmp_path)
    monkeypatch.setenv("MAP_PATIENT_PASSWORD", "x" * 16)
    monkeypatch.setattr(eval2_run, "check_backends", lambda urls, first: {"dataset": "d", "embedder": "e"})
    out = tmp_path / "run"
    eval2_run.main(["ask", str(questions), "--baseline-url", stub_arms[0], "--both-url", stub_arms[1],
                    "--runs", "1", "--out-dir", str(out), "--fhir-dir", str(fhir), "--no-tool-check"])
    for arm in eval2_run.ARMS:   # what judge.py and `traces` would add
        data = json.loads((out / f"{arm}.json").read_text())
        for r in data["results"]:
            r["correctness"] = {"correct": arm == "both", "key_fact_share": 1.0 if arm == "both" else 0.5}
            r["trace"] = {"tools_offered": [], "tool_calls": ["look_up_medlineplus"] if arm == "both" else [],
                          "model_calls": 2, "input_tokens": 1000, "output_tokens": 100, "models": []}
        (out / f"{arm}-judged.json").write_text(json.dumps(data))
    eval2_run.main(["log", "--out-dir", str(out), "--questions", str(questions), "--dry-run"])
    compare = (out / "compare.md").read_text()
    assert "| all | correct | 3 | 0.000 | 1.000 | +1.000 |" in compare
    assert "| all | medlineplus_calls | 3 | 0.000 | 1.000 | +1.000 |" in compare
    summary = eval2_run.summary_of(json.loads((out / "both-judged.json").read_text())["results"], eval2_run.PRICES)
    assert summary["all"]["used_look_up_medlineplus"] == 1.0
    assert summary["all"]["cost_total_usd"] == pytest.approx(3 * (1000 * 0.25 + 100 * 1.5) / 1e6, abs=1e-4)
    assert "source:new (code)" in summary and "category:explanation" in summary
