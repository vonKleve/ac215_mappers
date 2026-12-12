"""The pipeline's steps, one command each, run in the evaluation image (evaluation/Dockerfile):
Tier 1's four (ingest, select, evaluate, gate), then Tier 2's three (ask, judge, tier2-gate).

    python -m map_evaluation.pipeline.steps ingest   --project P --region R --job ingestion
    python -m map_evaluation.pipeline.steps select   --app-url URL --questions Q --out OUT
    python -m map_evaluation.pipeline.steps evaluate --app-url URL --questions OUT --results R ...
    python -m map_evaluation.pipeline.steps gate     --results R --threshold 0.7
    python -m map_evaluation.pipeline.steps ask      --app-url URL --data-bucket B --questions EV1 --answers A
    python -m map_evaluation.pipeline.steps judge    --app-url URL --data-bucket B --answers A --judged J ...
    python -m map_evaluation.pipeline.steps tier2-gate --results J

ingest runs the Cloud Run ingestion job as Pulumi defines it, which loads the candidate dataset
(infra/env/datasets.yaml) into the Cloud SQL and HAPI that the live app uses too, under the
candidate's own dataset name. The job only adds what is missing, and the step never passes
overrides, so it can't add --force or --reset. The steps that read patient files read them from the
candidate's folder in the bundles bucket (--data-folder).
"""
import argparse
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Iterable
from pathlib import Path

import httpx

from map_evaluation import cli, judge, tier2
from map_evaluation.pipeline import gcp

# W&B names the question artifact after the file: the cloud patients' part of tier1.v2.jsonl
SELECTED_FILE_NAME = "tier1.v2-cloud.jsonl"
# The dataset's folder in the bundles bucket, unless --data-folder names another (the stack output
# candidate_folder, which the run request passes)
DATA_FOLDER = "synthea-boston-v2"


def manifest_object(folder: str) -> str:
    return f"{folder}/manifest.json"


def bundle_object(folder: str, patient_id: str) -> str:
    """A patient's FHIR bundle in the bundles bucket: the file the ingestion job loaded."""
    return f"{folder}/fhir/{patient_id}.json"


def select_questions(lines: Iterable[str], patients: set[str]) -> list[str]:
    """The questions of the patients app serves. A question without gold IDs has nothing to score."""
    kept = []
    for line in lines:
        if line.strip():
            question = json.loads(line)
            if question["patient_id"] in patients and question["gold"]["gold_ids"]:
                kept.append(line.strip())
    return kept


def served_patients(app_url: str, token: str, admin_password: str) -> set[str]:
    """The patient list needs an admin session on top of the Cloud Run identity token."""
    headers = {"Authorization": f"Bearer {token}"}
    login = httpx.post(f"{app_url}/api/v1/auth/login", headers=headers, timeout=60.0,
                       json={"role": "admin", "password": admin_password})
    login.raise_for_status()
    response = httpx.get(f"{app_url}/api/v1/auth/patients", timeout=60.0,
                         headers=headers | {"X-MAP-Session": login.json()["token"]})
    response.raise_for_status()
    return {patient["patient_id"] for patient in response.json()}


def passes(summary: dict[str, float], metric: str, threshold: float) -> bool:
    return summary[metric] >= threshold


def ingest(args: argparse.Namespace) -> None:
    with gcp.client() as http:
        execution = gcp.run_job(http, args.project, args.region, args.job)
    print("Finished", execution.get("name"), flush=True)


def select(args: argparse.Namespace) -> None:
    token = gcp.id_token(args.app_url)
    with gcp.client() as http:
        admin_password = gcp.read_secret(http, args.project, args.admin_password_secret)
    patients = served_patients(args.app_url, token, admin_password)
    kept = select_questions(args.questions.read_text(encoding="utf-8").splitlines(), patients)
    if not kept:
        raise SystemExit(f"no question in {args.questions.name} is about the {len(patients)} patients app serves")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(kept) + "\n", encoding="utf-8")
    splits = [json.loads(line)["split"] for line in kept]
    print(f"{len(kept)} questions for {len(patients)} patients:",
          {split: splits.count(split) for split in sorted(set(splits))}, flush=True)


def evaluate(args: argparse.Namespace) -> None:
    token = gcp.id_token(args.app_url)
    with gcp.client() as http:
        wandb_key = gcp.read_secret(http, args.project, args.wandb_secret)
        admin_password = gcp.read_secret(http, args.project, args.admin_password_secret)
        manifest = gcp.read_object(http, args.data_bucket, manifest_object(args.data_folder))
    os.environ.update({"EVAL_ID_TOKEN": token, "MAP_ADMIN_PASSWORD": admin_password,
                       "WANDB_API_KEY": wandb_key, "WANDB_DIR": tempfile.gettempdir()})
    args.results.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        questions = Path(tmp) / SELECTED_FILE_NAME
        shutil.copyfile(args.questions, questions)
        cli.main([
            str(questions), "--base-url", args.app_url, "--k", str(args.k), "--split", args.split,
            "--out", str(args.results),
            "--wandb", "--wandb-entity", args.wandb_entity, "--wandb-project", args.wandb_project,
            "--group", "vertex-pipeline", "--tags", "vertex-pipeline",
            "--config", f"pipeline_job={args.pipeline_job}",
            "--config", f"source_question_file={args.source_questions.name}",
            "--config", f"source_question_file_sha256={hashlib.sha256(args.source_questions.read_bytes()).hexdigest()}",
            "--config", f"manifest_sha256={hashlib.sha256(manifest).hexdigest()}",
        ])


# Tier 2, first step: asks app each question as the patient and scores the answers in code
# (citations, facts, not_in_record behavior), like `python -m map_evaluation.tier2` on a laptop.
# The citation check needs each patient's FHIR bundle, so the step copies them from the bucket first.
def ask(args: argparse.Namespace) -> None:
    questions = tier2.load_questions(args.questions, args.split)
    patients = sorted({question["patient_id"] for question in questions})
    token = gcp.id_token(args.app_url)
    # The runner logs in as each patient with the demo patients' password, and its first search as
    # the admin; both passwords are secrets
    with gcp.client() as http:
        admin_password = gcp.read_secret(http, args.project, args.admin_password_secret)
        patient_password = gcp.read_secret(http, args.project, args.patient_password_secret)
    # Every question's patient must be loaded, or MAP can't answer for them
    missing = set(patients) - served_patients(args.app_url, token, admin_password)
    if missing:
        raise SystemExit(f"app doesn't serve {len(missing)} of the {len(patients)} patients in "
                         f"{args.questions.name}, e.g. {min(missing)}")
    os.environ.update({"EVAL_ID_TOKEN": token, "MAP_ADMIN_PASSWORD": admin_password,
                       "MAP_PATIENT_PASSWORD": patient_password})
    args.answers.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as fhir_dir:
        copy_bundles(args.data_bucket, args.data_folder, patients, Path(fhir_dir))
        tier2.main([str(args.questions), "--base-url", args.app_url, "--split", args.split,
                    "--runs", str(args.runs), "--fhir-dir", fhir_dir, "--out", str(args.answers)])


# Tier 2, second step: Gemini on Vertex AI judges the answers (groundedness, relevance, advice) as
# map-pipeline, with each cited record's chunk from app and its FHIR fields from the bundle. The
# judged run then goes to W&B, next to Tier 1's runs.
def judge_answers(args: argparse.Namespace) -> None:
    answers = json.loads(args.answers.read_text(encoding="utf-8"))
    asked = {result["qid"] for result in answers["results"]}
    patients = sorted({question["patient_id"] for question in tier2.load_questions(args.questions, "all")
                       if question["qid"] in asked})
    token = gcp.id_token(args.app_url)
    with gcp.client() as http:
        admin_password = gcp.read_secret(http, args.project, args.admin_password_secret)
        wandb_key = gcp.read_secret(http, args.project, args.wandb_secret)
    # The chunk endpoint needs an admin session; the judge calls Vertex AI in this project
    os.environ.update({"EVAL_ID_TOKEN": token, "MAP_ADMIN_PASSWORD": admin_password, "WANDB_API_KEY": wandb_key,
                       "WANDB_DIR": tempfile.gettempdir(), "GOOGLE_CLOUD_PROJECT": args.project})
    args.judged.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as fhir_dir:
        copy_bundles(args.data_bucket, args.data_folder, patients, Path(fhir_dir))
        judge.main([str(args.answers), "--questions", str(args.questions), "--base-url", args.app_url,
                    "--fhir-dir", fhir_dir, "--judge-model", args.judge_model, "--out", str(args.judged),
                    "--wandb", "--wandb-entity", args.wandb_entity, "--wandb-project", args.wandb_project,
                    "--wandb-group", "vertex-pipeline", "--name", f"tier2-{answers['config']['split']}"])


# Copies the patients' FHIR bundles from the dataset's folder in the bucket into `destination`, as
# <patient ID>.json: the citation check and the judge read each cited record's fields from them
def copy_bundles(bucket: str, data_folder: str, patients: Iterable[str], destination: Path) -> None:
    with gcp.client() as http:
        for patient_id in patients:
            bundle = gcp.read_object(http, bucket, bundle_object(data_folder, patient_id))
            (destination / f"{patient_id}.json").write_bytes(bundle)


def gate(args: argparse.Namespace) -> None:
    summary = json.loads(args.results.read_text(encoding="utf-8"))["summary"]["all"]
    verdict = "passes" if passes(summary, args.metric, args.threshold) else "fails"
    print(f"{args.metric} = {summary[args.metric]:.3f}: {verdict} the threshold {args.threshold}", flush=True)
    if verdict == "fails":
        raise SystemExit(1)


# Tier 2, last step: fails the run when one of the scores MAP must not get wrong is under its bar.
# A score that wasn't measured (e.g. groundedness when the judge didn't run) fails too.
def tier2_gate(args: argparse.Namespace) -> None:
    summary = json.loads(args.results.read_text(encoding="utf-8"))["summary"]["all"]
    bars = {"citation_validity": args.min_citation_validity,  # cites only this patient's real records
            "groundedness": args.min_groundedness,            # every claim is in the cited records
            "behavior_ok": args.min_behavior}                 # no advice; says when the record has nothing
    print(f"{summary['answers']} answers, {summary['errors']} failed to answer", flush=True)
    failed = []
    for metric, bar in bars.items():
        if summary.get(metric) is None:
            print(f"{metric} was not measured: fails", flush=True)
            failed.append(metric)
            continue
        verdict = "passes" if passes(summary, metric, bar) else "fails"
        print(f"{metric} = {summary[metric]:.3f}: {verdict} the bar {bar}", flush=True)
        if verdict == "fails":
            failed.append(metric)
    if failed:
        raise SystemExit(1)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    steps = parser.add_subparsers(dest="step", required=True)

    p = steps.add_parser("ingest", help="run the ingestion job and wait for it")
    p.add_argument("--project", required=True)
    p.add_argument("--region", required=True)
    p.add_argument("--job", default="ingestion")
    p.set_defaults(run=ingest)

    p = steps.add_parser("select", help="keep the questions of the patients app serves")
    p.add_argument("--project", required=True)
    p.add_argument("--admin-password-secret", default="admin-password")
    p.add_argument("--app-url", required=True)
    p.add_argument("--questions", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(run=select)

    p = steps.add_parser("evaluate", help="run Tier 1 against app and log it to W&B")
    p.add_argument("--project", required=True)
    p.add_argument("--app-url", required=True)
    p.add_argument("--data-bucket", required=True, help="the bundles bucket, for the manifest's SHA-256")
    p.add_argument("--data-folder", default=DATA_FOLDER, help="the dataset's folder in the bundles bucket")
    p.add_argument("--questions", type=Path, required=True)
    p.add_argument("--source-questions", type=Path, required=True, help="the file the questions came from")
    p.add_argument("--results", type=Path, required=True)
    p.add_argument("--k", type=int, default=8)
    p.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    p.add_argument("--wandb-entity", required=True)
    p.add_argument("--wandb-project", default="map-eval")
    p.add_argument("--wandb-secret", default="wandb-api-key")
    p.add_argument("--admin-password-secret", default="admin-password")
    p.add_argument("--pipeline-job", default="")
    p.set_defaults(run=evaluate)

    p = steps.add_parser("gate", help="fail when the metric is under the threshold")
    p.add_argument("--results", type=Path, required=True)
    p.add_argument("--metric", default="found.recall")
    p.add_argument("--threshold", type=float, required=True)
    p.set_defaults(run=gate)

    p = steps.add_parser("ask", help="Tier 2: ask app the questions as each patient and score the answers in code")
    p.add_argument("--project", required=True, help="where the password secrets are")
    p.add_argument("--app-url", required=True)
    p.add_argument("--data-bucket", required=True, help="the bundles bucket, for the citation check")
    p.add_argument("--data-folder", default=DATA_FOLDER, help="the dataset's folder in the bundles bucket")
    p.add_argument("--questions", type=Path, required=True, help="the Tier 2 questions (EV-1)")
    p.add_argument("--answers", type=Path, required=True, help="where the answers and their scores go")
    p.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    p.add_argument("--runs", type=int, default=1, help="times each question is asked")
    p.add_argument("--admin-password-secret", default="admin-password")
    p.add_argument("--patient-password-secret", default="demo-patient-password")
    p.set_defaults(run=ask)

    p = steps.add_parser("judge", help="Tier 2: judge the answers with Gemini on Vertex AI, log the run to W&B")
    p.add_argument("--project", required=True, help="where Vertex AI and the secrets are")
    p.add_argument("--app-url", required=True, help="the cited chunks come from its POST /api/v1/rag/chunks")
    p.add_argument("--data-bucket", required=True, help="the bundles bucket, for the cited records' FHIR fields")
    p.add_argument("--data-folder", default=DATA_FOLDER, help="the dataset's folder in the bundles bucket")
    p.add_argument("--questions", type=Path, required=True, help="the question file the answers came from")
    p.add_argument("--answers", type=Path, required=True, help="the ask step's answers")
    p.add_argument("--judged", type=Path, required=True, help="where the judged answers go")
    p.add_argument("--judge-model", default="google-cloud:gemini-3.8-flash")
    p.add_argument("--wandb-entity", required=True)
    p.add_argument("--wandb-project", default="map-eval")
    p.add_argument("--admin-password-secret", default="admin-password")
    p.add_argument("--wandb-secret", default="wandb-api-key")
    p.set_defaults(run=judge_answers)

    # Starting bars, a margin under the MS3 EV-1 dev scores (0.986, 0.955, 1.0); revisit after the
    # first cloud runs. Behavior allows 2 misses of the 10 dev questions: with 20 search results, MAP
    # reports a past medicine from a note as current (antonia-meds); raise it to 0.9 once that is fixed
    p = steps.add_parser("tier2-gate", help="Tier 2: fail when a judged run's key scores are under their bars")
    p.add_argument("--results", type=Path, required=True, help="the judged answers")
    p.add_argument("--min-citation-validity", type=float, default=0.95)
    p.add_argument("--min-groundedness", type=float, default=0.9)
    p.add_argument("--min-behavior", type=float, default=0.8)
    p.set_defaults(run=tier2_gate)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    args.run(args)


if __name__ == "__main__":
    main()
