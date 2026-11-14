"""Log a Tier 1 run to Weights & Biases: one W&B run per search setup.

What a run records, so runs can be compared and reproduced:
  config    what was measured (from the backend), plus the question file's hash and the git commit
  summary   every metric, overall and per question type, found and delivered ("trend/found.recall")
  table     one row per question, to find the questions a setup gets wrong
  artifacts the question file as a versioned dataset (input), and the results JSON (output)
"""
import hashlib
import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

from map_evaluation.models import QuestionResult

TABLE_COLUMNS = ["qid", "question_type", "split", "found_recall", "delivered_recall", "best_possible_recall",
                 "found_precision", "found_mrr", "found_average_precision", "found_hit",
                 "found_chunk_ids", "delivered_chunk_ids", "out_of_scope_chunks", "search_seconds"]


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True, timeout=5).stdout.strip()


def git_commit() -> str | None:
    """The evaluated code's commit, if this runs in a git checkout; "+dirty" when tracked files changed.

    The evaluation image has no .git: its build sets MAP_GIT_COMMIT (evaluation/Dockerfile)."""
    if commit := os.environ.get("MAP_GIT_COMMIT"):
        return commit
    try:
        commit = _git("rev-parse", "--short", "HEAD")
        return f"{commit}+dirty" if commit and _git("status", "--porcelain", "--untracked-files=no") else commit or None
    except (OSError, subprocess.SubprocessError):
        return None


def wandb_config(config: dict[str, object], *, questions_path: Path, split: str,
                 commit: str | None) -> dict[str, object]:
    return {**config, "split": split, "question_file": questions_path.name,
            "question_file_sha256": file_sha256(questions_path), "git_commit": commit}


def flat_summary(summary: dict[str, dict[str, float]]) -> dict[str, float]:
    """{"all": {"found.recall": 0.5}} -> {"all/found.recall": 0.5}, so W&B charts each one."""
    return {f"{group}/{metric}": value for group, row in summary.items() for metric, value in row.items()}


def table_rows(results: Sequence[QuestionResult]) -> list[list[object]]:
    return [[r.qid, r.question_type, r.split, r.found.recall, r.delivered.recall, r.found.best_possible_recall,
             r.found.precision, r.found.mrr, r.found.average_precision, r.found.hit,
             " ".join(r.found_chunk_ids), " ".join(r.delivered_chunk_ids), r.out_of_scope_chunks, r.search_seconds]
            for r in results]


def artifact_name(path: Path) -> str:
    # W&B artifact names allow letters, digits, dashes, underscores and dots
    return re.sub(r"[^A-Za-z0-9._-]+", "-", path.stem)


def log_run(wandb: ModuleType, *, project: str, entity: str | None, name: str | None, group: str | None,
            tags: Sequence[str], config: dict[str, object], summary: dict[str, dict[str, float]],
            results: Sequence[QuestionResult], questions_path: Path, results_path: Path) -> str:
    """Log one finished run and return its URL. `wandb` is passed in, so tests can use a fake."""
    run = wandb.init(project=project, entity=entity, name=name, group=group, tags=list(tags),
                     job_type="tier1-eval", config=config)
    try:
        dataset = wandb.Artifact(artifact_name(questions_path), type="dataset",
                                 metadata={"sha256": config["question_file_sha256"]})
        dataset.add_file(str(questions_path))
        if getattr(run, "offline", False):
            # use_artifact needs the server; an offline run still keeps the file, without the input link
            run.log_artifact(dataset)
        else:
            run.use_artifact(dataset)
        run.log({"questions": wandb.Table(columns=TABLE_COLUMNS, data=table_rows(results))})
        run.summary.update(flat_summary(summary))
        output = wandb.Artifact(f"tier1-results-{run.id}", type="results")
        output.add_file(str(results_path))
        run.log_artifact(output)
        return run.url or f"(offline run {run.id}: upload it with `wandb sync`)"
    finally:
        run.finish()
