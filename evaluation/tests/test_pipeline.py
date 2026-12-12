"""The Vertex AI pipeline: question selection, the gate, waiting for the ingestion job, the
compiled pipeline and the run request. Nothing reaches Google Cloud."""
import argparse
import contextlib
import json
import os
from pathlib import Path

import httpx
import pytest

from map_evaluation import cli, tracking
from map_evaluation.pipeline import __main__ as pipeline
from map_evaluation.pipeline import gcp, steps

SERVED, OTHER = "patient-served", "patient-other"


def question(qid: str, patient_id: str, gold_ids: list[str], split: str = "dev") -> str:
    return json.dumps({"qid": qid, "question": "What was my last HbA1c?", "question_type": "latest_value",
                       "patient_id": patient_id, "split": split,
                       "gold": {"gold_ids": gold_ids, "gold_chunks": {}}})


def test_select_keeps_the_questions_of_served_patients_that_have_gold() -> None:
    lines = [question("a", SERVED, ["obs-1"]), question("b", OTHER, ["obs-2"]),
             question("c", SERVED, []), "", question("d", SERVED, ["obs-3"], split="test")]

    kept = steps.select_questions(lines, {SERVED})

    assert [json.loads(line)["qid"] for line in kept] == ["a", "d"]


def results_file(tmp_path: Path, recall: float) -> Path:
    path = tmp_path / "results.json"
    path.write_text(json.dumps({"config": {}, "summary": {"all": {"found.recall": recall}}, "results": []}))
    return path


def test_the_gate_passes_at_the_threshold(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    steps.main(["gate", "--results", str(results_file(tmp_path, 0.7)), "--threshold", "0.7"])

    assert "passes" in capsys.readouterr().out


def test_the_gate_fails_the_step_under_the_threshold(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exit_:
        steps.main(["gate", "--results", str(results_file(tmp_path, 0.69)), "--threshold", "0.7"])

    assert exit_.value.code == 1


def judged_file(tmp_path: Path, **scores: float | None) -> Path:
    summary = {"answers": 30, "errors": 0, "citation_validity": 0.95, "groundedness": 0.9, "behavior_ok": 0.8}
    path = tmp_path / "judged.json"
    path.write_text(json.dumps({"config": {}, "summary": {"all": summary | scores}, "results": []}))
    return path


def test_the_tier2_gate_passes_at_its_bars(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    steps.main(["tier2-gate", "--results", str(judged_file(tmp_path))])

    assert capsys.readouterr().out.count("passes") == 3


@pytest.mark.parametrize("scores", [{"citation_validity": 0.94}, {"groundedness": 0.89}, {"behavior_ok": 0.7},
                                    {"groundedness": None}])
def test_the_tier2_gate_fails_when_a_score_is_low_or_not_measured(tmp_path: Path, scores: dict) -> None:
    with pytest.raises(SystemExit) as exit_:
        steps.main(["tier2-gate", "--results", str(judged_file(tmp_path, **scores))])

    assert exit_.value.code == 1


def test_the_ms3_ev1_dev_run_passes_the_tier2_gate(capsys: pytest.CaptureFixture) -> None:
    ms3_run = Path(__file__).resolve().parents[1] / "results/t2a-dev-judged.json"

    steps.main(["tier2-gate", "--results", str(ms3_run)])

    assert "fails" not in capsys.readouterr().out


def run_api(polls: list[dict]) -> tuple[httpx.Client, list[httpx.Request]]:
    """A fake Cloud Run API: the run call answers the first operation, each poll the next one."""
    answers, seen = iter(polls), []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=next(answers))

    return httpx.Client(transport=httpx.MockTransport(handle)), seen


def test_run_job_starts_the_job_without_overrides_and_waits_for_it() -> None:
    running = {"name": "projects/p/locations/r/operations/op1", "metadata": {"name": "exec-1"}}
    done = running | {"done": True, "response": {"name": "exec-1", "taskCount": 1, "succeededCount": 1}}
    http, seen = run_api([running, running, done])

    execution = gcp.run_job(http, "p", "r", "ingestion", sleep=lambda _: None)

    assert execution["name"] == "exec-1"
    assert str(seen[0].url) == "https://run.googleapis.com/v2/projects/p/locations/r/jobs/ingestion:run"
    assert json.loads(seen[0].content) == {}   # no overrides: the job runs as Pulumi defines it
    assert len(seen) == 3


@pytest.mark.parametrize("done", [
    {"done": True, "error": {"message": "Task failed"}},
    {"done": True, "response": {"name": "exec-1", "taskCount": 1, "succeededCount": 0, "failedCount": 1}},
])
def test_run_job_fails_when_the_execution_fails(done: dict) -> None:
    http, _ = run_api([{"name": "projects/p/locations/r/operations/op1"} | done])

    with pytest.raises(RuntimeError, match="ingestion failed"):
        gcp.run_job(http, "p", "r", "ingestion", sleep=lambda _: None)


def test_the_pipeline_runs_its_steps_uncached_in_the_image() -> None:
    spec = pipeline.compile_spec("registry/evaluation@sha256:abc")

    tasks = spec["root"]["dag"]["tasks"]
    assert sorted(task["taskInfo"]["name"] for task in tasks.values()) == [
        "1 ingest", "2 select questions", "3 evaluate search", "4 gate",
        "tier 2: ask", "tier 2: gate", "tier 2: judge"]
    # Tier 2 waits only for ingest, so it runs next to Tier 1; then judge, then gate
    assert tasks["ask-questions"]["dependentTasks"] == ["ingest"]
    assert tasks["judge-answers"]["dependentTasks"] == ["ask-questions"]
    assert tasks["tier2-gate"]["dependentTasks"] == ["judge-answers"]
    assert not any(task.get("cachingOptions", {}).get("enableCache") for task in tasks.values())
    images = {executor["container"]["image"] for executor in spec["deploymentSpec"]["executors"].values()}
    assert images == {"registry/evaluation@sha256:abc"}
    defaults = spec["root"]["inputDefinitions"]["parameters"]
    assert defaults["threshold"]["defaultValue"] == 0.7
    assert defaults["split"]["defaultValue"] == "dev"
    assert defaults["judge_model"]["defaultValue"] == "google-cloud:gemini-3.8-flash"
    assert defaults["tier2_min_behavior"]["defaultValue"] == 0.8


def test_the_image_is_named_by_digest_alone() -> None:
    # Pulumi's ref keeps the tag; Vertex AI refuses an image URI with both
    ref = "us-east1-docker.pkg.dev/p/map/evaluation:latest@sha256:abc"

    assert pipeline.by_digest(ref) == "us-east1-docker.pkg.dev/p/map/evaluation@sha256:abc"
    assert pipeline.by_digest("localhost:5000/evaluation@sha256:abc") == "localhost:5000/evaluation@sha256:abc"


STACK_OUTPUTS = {"project": "p", "region": "us-east1", "app_url": "https://app", "evaluation_image": "img@sha256:1",
                 "pipeline_service_account": "map-pipeline@p.iam.gserviceaccount.com", "pipeline_bucket": "p-pipe",
                 "data_bundles_bucket": "p-data", "ingestion_job": "ingestion",
                 # what the live app serves: the cluster's public URL, and its dataset
                 "frontend_url": "https://map.example", "live_dataset": "synthea-boston-v2-demo",
                 "candidate_dataset": "synthea-boston-v3", "candidate_folder": "synthea-boston-v3"}
SUBMIT_ARGS = {"k": 8, "split": "dev", "threshold": 0.7, "wandb_entity": "team", "wandb_project": "map-eval",
               "tier2_runs": 1}


def test_the_run_request_comes_from_the_stack_outputs() -> None:
    request = pipeline.job_request(STACK_OUTPUTS, argparse.Namespace(**SUBMIT_ARGS), "map-eval-tier1-1")

    assert request["serviceAccount"] == "map-pipeline@p.iam.gserviceaccount.com"
    assert request["runtimeConfig"]["gcsOutputDirectory"] == "gs://p-pipe/pipeline-root"
    assert request["runtimeConfig"]["parameterValues"]["threshold"] == 0.7
    assert request["runtimeConfig"]["parameterValues"]["tier2_runs"] == 1


def test_the_run_scores_the_candidate_on_the_cloud_run_app_never_the_live_one() -> None:
    # Cloud Run serves the candidate (infra/env/datasets.yaml); the cluster behind frontend_url serves
    # visitors the live dataset, and the run must not touch it
    values = pipeline.job_request(STACK_OUTPUTS, argparse.Namespace(**SUBMIT_ARGS), "run")["runtimeConfig"]["parameterValues"]

    assert values["app_url"] == "https://app"
    assert "https://map.example" not in json.dumps(values)
    # the ingest step runs the Cloud Run job, which Pulumi defines to load the candidate
    assert values["ingestion_job"] == "ingestion"
    # patient files come from the candidate's folder
    assert values["data_folder"] == "synthea-boston-v3"


def test_a_stack_from_before_the_datasets_file_reads_the_demos_folder() -> None:
    outputs = {key: value for key, value in STACK_OUTPUTS.items() if "dataset" not in key and "folder" not in key}

    values = pipeline.job_request(outputs, argparse.Namespace(**SUBMIT_ARGS), "run")["runtimeConfig"]["parameterValues"]

    assert values["data_folder"] == "synthea-boston-v2"


def test_every_step_that_reads_patient_files_gets_the_data_folder() -> None:
    spec = pipeline.compile_spec("registry/evaluation@sha256:abc")

    assert spec["root"]["inputDefinitions"]["parameters"]["data_folder"]["defaultValue"] == "synthea-boston-v2"
    tasks = spec["root"]["dag"]["tasks"]
    for task in ("evaluate-search", "ask-questions", "judge-answers"):
        assert tasks[task]["inputs"]["parameters"]["data_folder"] == {"componentInputParameter": "data_folder"}, task


class FakeVertex:
    """Vertex AI Pipelines: accepts the run, then reports `states` one poll at a time."""

    def __init__(self, *states: str) -> None:
        self.states = list(states)
        self.started: list[dict] = []

    def post(self, url: str, params: dict, json: dict) -> httpx.Response:
        self.started.append(json)
        return httpx.Response(200, json={"name": "projects/p/locations/us-east1/pipelineJobs/run"},
                              request=httpx.Request("POST", url))

    def get(self, url: str) -> httpx.Response:
        return httpx.Response(200, json={"state": self.states.pop(0)}, request=httpx.Request("GET", url))


def submit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vertex: FakeVertex) -> None:
    outputs = tmp_path / "outputs.json"
    outputs.write_text(json.dumps(STACK_OUTPUTS))
    monkeypatch.setattr(pipeline.gcp, "client", lambda: contextlib.nullcontext(vertex))
    monkeypatch.setattr(pipeline.time, "sleep", lambda seconds: None)
    pipeline.submit(argparse.Namespace(stack_outputs=outputs, wait=True, **SUBMIT_ARGS))


def test_submit_waits_and_succeeds_only_when_the_run_succeeds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # CD's ML flow opens the promotion pull request only when this exits 0
    vertex = FakeVertex("PIPELINE_STATE_RUNNING", "PIPELINE_STATE_SUCCEEDED")

    submit(tmp_path, monkeypatch, vertex)

    assert vertex.states == []
    assert vertex.started[0]["runtimeConfig"]["parameterValues"]["data_folder"] == "synthea-boston-v3"


@pytest.mark.parametrize("end", ["PIPELINE_STATE_FAILED", "PIPELINE_STATE_CANCELLED"])
def test_submit_fails_when_a_gate_fails_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: str) -> None:
    # A gate that fails (Tier 1 or Tier 2) fails its step, so the run ends FAILED and nothing is promoted
    with pytest.raises(SystemExit) as stopped:
        submit(tmp_path, monkeypatch, FakeVertex("PIPELINE_STATE_RUNNING", end))

    assert stopped.value.code == 1


# The ask step with Google Cloud and the Tier 2 runner faked: app serves `served` (to the admin
# password only), each secret holds "<name>-value", the bucket holds a bundle for every patient, and
# tier2.main records what it was called with, which bundles it found and the login settings it got
def fake_ask(monkeypatch: pytest.MonkeyPatch, served: set[str]) -> list[dict]:
    calls = []

    def served_patients(app_url: str, token: str, admin_password: str) -> set[str]:
        assert admin_password == "admin-password-value"
        return served

    def tier2_main(argv: list[str]) -> None:
        fhir_dir = Path(argv[argv.index("--fhir-dir") + 1])
        calls.append({"argv": argv, "bundles": sorted(path.name for path in fhir_dir.iterdir()),
                      **{name: os.environ.get(name)
                         for name in ("EVAL_ID_TOKEN", "MAP_ADMIN_PASSWORD", "MAP_PATIENT_PASSWORD")}})

    for name in ("EVAL_ID_TOKEN", "MAP_ADMIN_PASSWORD", "MAP_PATIENT_PASSWORD"):
        monkeypatch.setenv(name, "before")   # restored after the test
    monkeypatch.setattr(gcp, "id_token", lambda audience: "token-1")
    monkeypatch.setattr(steps, "served_patients", served_patients)
    monkeypatch.setattr(gcp, "client", contextlib.nullcontext)
    monkeypatch.setattr(gcp, "read_secret", lambda http, project, secret: f"{secret}-value")
    monkeypatch.setattr(gcp, "read_object", lambda http, bucket, name: f"{bucket}/{name}".encode())
    monkeypatch.setattr(steps.tier2, "main", tier2_main)
    return calls


def ask_args(tmp_path: Path) -> list[str]:
    questions = tmp_path / "ev-1.jsonl"
    questions.write_text("\n".join([question("a", SERVED, []), question("b", SERVED, ["obs-1"]),
                                    question("c", OTHER, [], split="test")]))
    return ["ask", "--project", "p", "--app-url", "https://app", "--data-bucket", "p-data",
            "--questions", str(questions), "--answers", str(tmp_path / "out" / "answers.json")]


def test_ask_copies_the_patients_bundles_and_runs_tier2_against_app(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_ask(monkeypatch, served={SERVED})

    steps.main(ask_args(tmp_path))

    # Dev questions only: one patient, so one bundle, read from where the ingestion job reads it
    assert calls[0]["bundles"] == [f"{SERVED}.json"]
    # The runner calls app with the step's identity token and logs in with the two password secrets
    assert calls[0]["EVAL_ID_TOKEN"] == "token-1"
    assert calls[0]["MAP_ADMIN_PASSWORD"] == "admin-password-value"
    assert calls[0]["MAP_PATIENT_PASSWORD"] == "demo-patient-password-value"
    argv = calls[0]["argv"]
    assert argv[argv.index("--base-url") + 1] == "https://app"
    assert argv[argv.index("--split") + 1] == "dev"
    assert argv[argv.index("--runs") + 1] == "1"
    assert (tmp_path / "out").is_dir()


def test_ask_and_judge_read_patient_files_from_the_datasets_folder(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    fake_ask(monkeypatch, served={SERVED})
    read = []
    monkeypatch.setattr(gcp, "read_object", lambda http, bucket, name: read.append(name) or b"{}")

    steps.main(ask_args(tmp_path) + ["--data-folder", "synthea-boston-v3"])
    steps.copy_bundles("p-data", steps.DATA_FOLDER, [SERVED], tmp_path)   # the judge's, with the default

    assert read == [f"synthea-boston-v3/fhir/{SERVED}.json", f"synthea-boston-v2/fhir/{SERVED}.json"]


def test_ask_stops_when_app_does_not_serve_a_patient(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_ask(monkeypatch, served={OTHER})

    with pytest.raises(SystemExit, match="doesn't serve 1 of the 1 patients"):
        steps.main(ask_args(tmp_path))

    assert calls == []


def test_judge_reads_chunks_from_app_judges_on_vertex_and_logs_to_wandb(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def judge_main(argv: list[str]) -> None:
        fhir_dir = Path(argv[argv.index("--fhir-dir") + 1])
        calls.append({"argv": argv, "bundles": sorted(path.name for path in fhir_dir.iterdir()),
                      **{name: os.environ.get(name) for name in
                         ("EVAL_ID_TOKEN", "MAP_ADMIN_PASSWORD", "WANDB_API_KEY", "GOOGLE_CLOUD_PROJECT")}})

    for name in ("EVAL_ID_TOKEN", "MAP_ADMIN_PASSWORD", "WANDB_API_KEY", "WANDB_DIR", "GOOGLE_CLOUD_PROJECT"):
        monkeypatch.setenv(name, "before")   # restored after the test
    monkeypatch.setattr(gcp, "id_token", lambda audience: "token-1")
    monkeypatch.setattr(gcp, "client", contextlib.nullcontext)
    monkeypatch.setattr(gcp, "read_secret", lambda http, project, secret: f"{secret}-value")
    monkeypatch.setattr(gcp, "read_object", lambda http, bucket, name: f"{bucket}/{name}".encode())
    monkeypatch.setattr(steps.judge, "main", judge_main)
    questions = tmp_path / "ev-1.jsonl"
    questions.write_text("\n".join([question("a", SERVED, []), question("c", OTHER, [], split="test")]))
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"config": {"split": "dev"}, "results": [{"qid": "a", "run": 1}]}))

    steps.main(["judge", "--project", "p", "--app-url", "https://app", "--data-bucket", "p-data",
                "--questions", str(questions), "--answers", str(answers), "--judged", str(tmp_path / "j" / "judged.json"),
                "--wandb-entity", "team"])

    # Only the answered questions' patients' bundles; the judge runs as the pipeline, on Vertex AI
    assert calls[0]["bundles"] == [f"{SERVED}.json"]
    assert calls[0]["EVAL_ID_TOKEN"] == "token-1"
    assert calls[0]["MAP_ADMIN_PASSWORD"] == "admin-password-value"
    assert calls[0]["WANDB_API_KEY"] == "wandb-api-key-value"
    assert calls[0]["GOOGLE_CLOUD_PROJECT"] == "p"
    argv = calls[0]["argv"]
    assert argv[argv.index("--base-url") + 1] == "https://app"   # the cited chunks come from app
    assert argv[argv.index("--judge-model") + 1] == "google-cloud:gemini-3.8-flash"
    assert argv[argv.index("--wandb-group") + 1] == "vertex-pipeline"
    assert argv[argv.index("--name") + 1] == "tier2-dev"
    assert (tmp_path / "j").is_dir()


def test_the_image_commit_names_the_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAP_GIT_COMMIT", "abc1234")

    assert tracking.git_commit() == "abc1234"


def test_config_pairs_are_parsed_and_checked() -> None:
    parser, _ = cli.parse_args(["q.jsonl"])

    assert cli.extra_config(["pipeline_job=run-1", "a=b=c"], parser) == {"pipeline_job": "run-1", "a": "b=c"}
    with pytest.raises(SystemExit):
        cli.extra_config(["no-equals"], parser)


def test_select_logs_in_as_admin_and_lists_patients_with_both_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(200, json={"token": "session"})
        return httpx.Response(200, json=[{"patient_id": SERVED}])

    http = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, "post", lambda url, **kwargs: http.post(url, **kwargs))
    monkeypatch.setattr(httpx, "get", lambda url, **kwargs: http.get(url, **kwargs))

    patients = steps.served_patients("http://app", "id-token", "admin-pw")

    assert patients == {SERVED}
    assert json.loads(seen[0].content) == {"role": "admin", "password": "admin-pw"}
    assert seen[0].headers["Authorization"] == "Bearer id-token"
    assert seen[1].headers["Authorization"] == "Bearer id-token"
    assert seen[1].headers["X-MAP-Session"] == "session"
