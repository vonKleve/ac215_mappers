"""The Vertex AI pipeline: question selection, the gate, waiting for the ingestion job, the
compiled pipeline and the run request. Nothing reaches Google Cloud."""
import argparse
import json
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


def test_the_pipeline_runs_four_uncached_steps_in_the_image() -> None:
    spec = pipeline.compile_spec("registry/evaluation@sha256:abc")

    tasks = spec["root"]["dag"]["tasks"]
    assert sorted(task["taskInfo"]["name"] for task in tasks.values()) == [
        "1 ingest", "2 select questions", "3 evaluate search", "4 gate"]
    assert not any(task.get("cachingOptions", {}).get("enableCache") for task in tasks.values())
    images = {executor["container"]["image"] for executor in spec["deploymentSpec"]["executors"].values()}
    assert images == {"registry/evaluation@sha256:abc"}
    defaults = spec["root"]["inputDefinitions"]["parameters"]
    assert defaults["threshold"]["defaultValue"] == 0.7
    assert defaults["split"]["defaultValue"] == "dev"


def test_the_image_is_named_by_digest_alone() -> None:
    # Pulumi's ref keeps the tag; Vertex AI refuses an image URI with both
    ref = "us-east1-docker.pkg.dev/p/map/evaluation:latest@sha256:abc"

    assert pipeline.by_digest(ref) == "us-east1-docker.pkg.dev/p/map/evaluation@sha256:abc"
    assert pipeline.by_digest("localhost:5000/evaluation@sha256:abc") == "localhost:5000/evaluation@sha256:abc"


def test_the_run_request_comes_from_the_stack_outputs() -> None:
    outputs = {"project": "p", "region": "us-east1", "app_url": "https://app", "evaluation_image": "img@sha256:1",
               "pipeline_service_account": "map-pipeline@p.iam.gserviceaccount.com", "pipeline_bucket": "p-pipe",
               "data_bundles_bucket": "p-data", "ingestion_job": "ingestion"}
    args = argparse.Namespace(k=8, split="dev", threshold=0.7, wandb_entity="team", wandb_project="map-eval")

    request = pipeline.job_request(outputs, args, "map-eval-tier1-1")

    assert request["serviceAccount"] == "map-pipeline@p.iam.gserviceaccount.com"
    assert request["runtimeConfig"]["gcsOutputDirectory"] == "gs://p-pipe/pipeline-root"
    assert request["runtimeConfig"]["parameterValues"]["threshold"] == 0.7
    assert request["runtimeConfig"]["parameterValues"]["app_url"] == "https://app"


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
