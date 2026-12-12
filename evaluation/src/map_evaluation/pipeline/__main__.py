"""Build the Tier 1 evaluation pipeline and start a run on Vertex AI Pipelines.

    cd infra && pulumi stack output --json | uv run --project ../evaluation \
        python -m map_evaluation.pipeline submit --stack-outputs - --wait
    uv run python -m map_evaluation.pipeline compile --image IMAGE --out pipeline.json

Each step is a container of the evaluation image that runs one command of steps.py, as the service
account map-pipeline. No step is cached, so each run measures the stack as it is.
"""
import argparse
import json
import re
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from kfp import compiler, dsl

from map_evaluation.pipeline import gcp
from map_evaluation.pipeline.steps import DATA_FOLDER

STEPS = ["python", "-m", "map_evaluation.pipeline.steps"]
QUESTIONS_IN_IMAGE = "/app/datasets/tier1.v2.jsonl"
# Tier 2's questions: EV-1, whose 5 patients are the 5 the cloud serves
TIER2_QUESTIONS_IN_IMAGE = "/app/datasets/ev-1.jsonl"
WANDB_ENTITY = "hkdubu-harvard-university"
DONE = {"PIPELINE_STATE_SUCCEEDED", "PIPELINE_STATE_FAILED", "PIPELINE_STATE_CANCELLED"}


def build_pipeline(image: str):
    """The pipeline, with every step in `image` (the image is fixed when the pipeline is compiled)."""

    @dsl.container_component
    def ingest(project: str, region: str, job: str):
        return dsl.ContainerSpec(image=image, command=STEPS,
                                 args=["ingest", "--project", project, "--region", region, "--job", job])

    @dsl.container_component
    def select_questions(project: str, app_url: str, questions: dsl.Output[dsl.Dataset]):
        return dsl.ContainerSpec(image=image, command=STEPS,
                                 args=["select", "--project", project, "--app-url", app_url,
                                       "--questions", QUESTIONS_IN_IMAGE, "--out", questions.path])

    @dsl.container_component
    def evaluate_search(project: str, app_url: str, data_bucket: str, data_folder: str, k: int, split: str,
                        wandb_entity: str, wandb_project: str, questions: dsl.Input[dsl.Dataset],
                        results: dsl.Output[dsl.Artifact]):
        return dsl.ContainerSpec(image=image, command=STEPS, args=[
            "evaluate", "--project", project, "--app-url", app_url, "--data-bucket", data_bucket,
            "--data-folder", data_folder,
            "--k", k, "--split", split, "--wandb-entity", wandb_entity, "--wandb-project", wandb_project,
            "--pipeline-job", dsl.PIPELINE_JOB_NAME_PLACEHOLDER, "--questions", questions.path,
            "--source-questions", QUESTIONS_IN_IMAGE, "--results", results.path])

    @dsl.container_component
    def gate(threshold: float, results: dsl.Input[dsl.Artifact]):
        return dsl.ContainerSpec(image=image, command=STEPS,
                                 args=["gate", "--results", results.path, "--threshold", threshold])

    # Tier 2: ask app the EV-1 questions as each patient, and score the answers in code
    @dsl.container_component
    def ask_questions(project: str, app_url: str, data_bucket: str, data_folder: str, split: str, runs: int,
                      answers: dsl.Output[dsl.Artifact]):
        return dsl.ContainerSpec(image=image, command=STEPS, args=[
            "ask", "--project", project, "--app-url", app_url, "--data-bucket", data_bucket,
            "--data-folder", data_folder,
            "--questions", TIER2_QUESTIONS_IN_IMAGE, "--split", split, "--runs", runs, "--answers", answers.path])

    # Tier 2: Gemini on Vertex AI judges the answers, and the run goes to W&B
    @dsl.container_component
    def judge_answers(project: str, app_url: str, data_bucket: str, data_folder: str, judge_model: str,
                      wandb_entity: str, wandb_project: str, answers: dsl.Input[dsl.Artifact],
                      judged: dsl.Output[dsl.Artifact]):
        return dsl.ContainerSpec(image=image, command=STEPS, args=[
            "judge", "--project", project, "--app-url", app_url, "--data-bucket", data_bucket,
            "--data-folder", data_folder,
            "--questions", TIER2_QUESTIONS_IN_IMAGE, "--answers", answers.path, "--judged", judged.path,
            "--judge-model", judge_model, "--wandb-entity", wandb_entity, "--wandb-project", wandb_project])

    # Tier 2: fails the run when a key score is under its bar
    @dsl.container_component
    def tier2_gate(min_citation_validity: float, min_groundedness: float, min_behavior: float,
                   judged: dsl.Input[dsl.Artifact]):
        return dsl.ContainerSpec(image=image, command=STEPS, args=[
            "tier2-gate", "--results", judged.path, "--min-citation-validity", min_citation_validity,
            "--min-groundedness", min_groundedness, "--min-behavior", min_behavior])

    @dsl.pipeline(name="map-eval-tier1",
                  description="Load the candidate dataset, score it with Tier 1 and Tier 2 on the Cloud Run app, "
                              "log both to W&B, gate both")
    def pipeline(project: str, region: str, app_url: str, data_bucket: str, ingestion_job: str = "ingestion",
                 data_folder: str = DATA_FOLDER, k: int = 8, split: str = "dev", threshold: float = 0.7,
                 wandb_entity: str = WANDB_ENTITY, wandb_project: str = "map-eval", tier2_runs: int = 1,
                 judge_model: str = "google-cloud:gemini-3.8-flash", tier2_min_citation_validity: float = 0.95,
                 tier2_min_groundedness: float = 0.9, tier2_min_behavior: float = 0.8):
        loaded = ingest(project=project, region=region, job=ingestion_job).set_display_name("1 ingest")
        selected = select_questions(project=project, app_url=app_url).set_display_name("2 select questions").after(loaded)
        scored = evaluate_search(project=project, app_url=app_url, data_bucket=data_bucket, data_folder=data_folder,
                                 k=k, split=split, wandb_entity=wandb_entity, wandb_project=wandb_project,
                                 questions=selected.outputs["questions"]).set_display_name("3 evaluate search")
        checked = gate(threshold=threshold, results=scored.outputs["results"]).set_display_name("4 gate")
        # Tier 2 starts after ingest too, so it runs next to Tier 1
        asked = ask_questions(project=project, app_url=app_url, data_bucket=data_bucket, data_folder=data_folder,
                              split=split, runs=tier2_runs).set_display_name("tier 2: ask").after(loaded)
        judged = judge_answers(project=project, app_url=app_url, data_bucket=data_bucket, data_folder=data_folder,
                               judge_model=judge_model, wandb_entity=wandb_entity, wandb_project=wandb_project,
                               answers=asked.outputs["answers"]).set_display_name("tier 2: judge")
        tier2_checked = tier2_gate(min_citation_validity=tier2_min_citation_validity,
                                   min_groundedness=tier2_min_groundedness, min_behavior=tier2_min_behavior,
                                   judged=judged.outputs["judged"]).set_display_name("tier 2: gate")
        for task in (loaded, selected, scored, checked, asked, judged, tier2_checked):
            task.set_caching_options(False)

    return pipeline


def compile_spec(image: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "pipeline.json"
        compiler.Compiler().compile(build_pipeline(image), str(path))
        return json.loads(path.read_text())


def by_digest(image: str) -> str:
    """repo/name:tag@sha256:... -> repo/name@sha256:...: Vertex AI refuses a tag next to a digest."""
    return re.sub(r":[^/@]+@", "@", image)


def job_request(outputs: dict, args: argparse.Namespace, job_id: str) -> dict:
    """The PipelineJob to create, from the Pulumi stack outputs."""
    return {
        "displayName": job_id,
        "pipelineSpec": compile_spec(by_digest(outputs["evaluation_image"])),
        "serviceAccount": outputs["pipeline_service_account"],
        "runtimeConfig": {
            "gcsOutputDirectory": f"gs://{outputs['pipeline_bucket']}/pipeline-root",
            "parameterValues": {
                "project": outputs["project"], "region": outputs["region"], "app_url": outputs["app_url"],
                "data_bucket": outputs["data_bundles_bucket"], "ingestion_job": outputs["ingestion_job"],
                # the candidate's folder (infra/env/datasets.yaml); a stack from before it, the demo's
                "data_folder": outputs.get("candidate_folder", DATA_FOLDER),
                "k": args.k, "split": args.split, "threshold": args.threshold,
                "wandb_entity": args.wandb_entity, "wandb_project": args.wandb_project,
                "tier2_runs": args.tier2_runs,
            },
        },
    }


def submit(args: argparse.Namespace) -> None:
    source = sys.stdin if str(args.stack_outputs) == "-" else args.stack_outputs.open()
    outputs = json.load(source)
    project, region = outputs["project"], outputs["region"]
    job_id = f"map-eval-tier1-{datetime.now(UTC):%Y%m%d-%H%M%S}"
    api = f"https://{region}-aiplatform.googleapis.com/v1"
    with gcp.client() as http:
        response = http.post(f"{api}/projects/{project}/locations/{region}/pipelineJobs",
                             params={"pipelineJobId": job_id}, json=job_request(outputs, args, job_id))
        if response.is_error:
            raise SystemExit(f"Vertex AI refused the run: {response.status_code} {response.text}")
        name = response.json()["name"]
        print(f"Started {job_id}: https://console.cloud.google.com/vertex-ai/locations/{region}"
              f"/pipelines/runs/{job_id}?project={project}", flush=True)
        if not args.wait:
            return
        state = ""
        while state not in DONE:
            time.sleep(30)
            response = http.get(f"{api}/{name}")
            response.raise_for_status()
            if (new := response.json().get("state", "")) != state:
                state = new
                print(f"{datetime.now():%H:%M:%S} {state}", flush=True)
    if state != "PIPELINE_STATE_SUCCEEDED":
        raise SystemExit(1)


def compile_command(args: argparse.Namespace) -> None:
    args.out.write_text(json.dumps(compile_spec(args.image), indent=2))
    print("Wrote", args.out)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("submit", help="start a run on Vertex AI Pipelines")
    p.add_argument("--stack-outputs", type=Path, required=True,
                   help="`pulumi stack output --json`, as a file, or - for standard input")
    p.add_argument("--threshold", type=float, default=0.7, help="the lowest Recall@K that passes the gate")
    p.add_argument("--k", type=int, default=8)
    p.add_argument("--split", choices=["dev", "test", "all"], default="dev",
                   help="test is for a final run only: the gate must not be tuned on it")
    p.add_argument("--wandb-entity", default=WANDB_ENTITY)
    p.add_argument("--wandb-project", default="map-eval")
    p.add_argument("--tier2-runs", type=int, default=1, help="times Tier 2 asks each EV-1 question")
    p.add_argument("--wait", action="store_true", help="wait for the run; exit 1 unless it succeeds")
    p.set_defaults(run=submit)

    p = commands.add_parser("compile", help="write the pipeline spec, without starting anything")
    p.add_argument("--image", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(run=compile_command)

    args = parser.parse_args(argv)
    args.run(args)


if __name__ == "__main__":
    main()
