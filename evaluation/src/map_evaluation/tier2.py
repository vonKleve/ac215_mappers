# Tier 2 runner: asks MAP each EV-1 question through POST /api/v1/me/ask, as the patient
# would, and scores every answer in code (citations, facts, not_in_record behavior).
# The answers are saved with their scores, so the judge can score them later without asking again.
#
#   uv run python -m map_evaluation.tier2 datasets/ev-1.jsonl --runs 3 --out tier2-dev.json
#
# Against Cloud Run: set EVAL_ID_TOKEN (from `gcloud auth print-identity-token`) and --base-url.
# --wandb logs the run to W&B (needs WANDB_API_KEY, e.g. `uv run --env-file ../secrets/secrets.env`).
# --rescore scores the answers of an earlier --out file again, without asking MAP.
import argparse
import hashlib
import json
import os
import statistics
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from map_evaluation.citations import record_ids, score_citations
from map_evaluation.facts import says_not_found, score_facts

ROOT = Path(__file__).resolve().parents[3]
FHIR_DIR = ROOT / "data/raw/synthea-boston-v2/fhir"
# Code checks, then the judge's scores (empty until the judge has run, see judge.py)
COLUMNS = ("answers", "errors", "citation_validity", "gold_recall", "fact_accuracy", "all_facts",
           "behavior_ok", "groundedness", "relevance", "seconds_p50")


class MapClient:
    def __init__(self, base_url: str, id_token: str | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        # Cloud Run rejects calls without an identity token; a local backend needs none
        self.headers = {"Content-Type": "application/json"}
        if id_token:
            self.headers["Authorization"] = f"Bearer {id_token}"

    def _post(self, path: str, body: dict, session: str | None = None) -> dict:
        headers = self.headers | ({"X-MAP-Session": session} if session else {})
        request = urllib.request.Request(self.base_url + path, json.dumps(body).encode(), headers)
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.load(response)

    # Signs in as the patient (no password); returns a session token that lasts 8 hours
    def login(self, patient_id: str) -> str:
        return self._post("/api/v1/auth/login", {"role": "patient", "patient_id": patient_id})["token"]

    # Asks one question as a new conversation and returns the answer text
    def ask(self, session: str, question: str) -> str:
        body = {"messages": [{"role": "user", "content": question}]}
        return self._post("/api/v1/me/ask", body, session)["response"]


# EV-1 questions of one split ("all" for both)
def load_questions(path: Path, split: str) -> list[dict]:
    questions = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [q for q in questions if split == "all" or q["split"] == split]


# Scores one answer in code; behavior is only checked for not_in_record (decline needs the judge)
def score_answer(question: dict, answer: str, record: frozenset[str]) -> dict:
    citations = score_citations(answer, record, frozenset(question["gold"]["gold_ids"]))
    facts = score_facts(answer, question["question_type"], question["expected_facts"])
    behavior_ok = says_not_found(answer) if question["expected_behavior"] == "not_in_record" else None
    return {"citations": citations.model_dump(), "facts": facts.model_dump(), "behavior_ok": behavior_ok}


# Asks every question `runs` times; answers vary between runs, so the scores are averaged later
def evaluate(questions: list[dict], client: MapClient, runs: int, fhir_dir: Path) -> list[dict]:
    sessions, records, results = {}, {}, []
    for number, question in enumerate(questions, start=1):
        patient_id = question["patient_id"]
        if patient_id not in sessions:
            sessions[patient_id] = client.login(patient_id)
            records[patient_id] = record_ids(fhir_dir / f"{patient_id}.json")
        for run in range(1, runs + 1):
            result = {"qid": question["qid"], "run": run, "split": question["split"],
                      "question_type": question["question_type"],
                      "expected_behavior": question["expected_behavior"]}
            start = time.perf_counter()
            try:
                answer = client.ask(sessions[patient_id], question["question"])
            except urllib.error.HTTPError as error:
                # Keep going: one failed call shouldn't stop the run
                result["error"] = f"HTTP {error.code}: {error.read().decode(errors='replace')[:300]}"
            except (urllib.error.URLError, TimeoutError) as error:
                result["error"] = str(error)
            else:
                result |= {"answer": answer, "seconds": round(time.perf_counter() - start, 2)}
                result |= score_answer(question, answer, records[patient_id])
            results.append(result)
        print(f"[{number}/{len(questions)}] {question['qid']}", flush=True)
    return results


# Mean of the values that apply (None means "not scored for this answer")
def _mean(values: list) -> float | None:
    values = [v for v in values if v is not None]
    return round(statistics.mean(values), 3) if values else None


# Whether the answer behaved as expected: code checks not_in_record, the judge checks decline
def behavior_ok(result: dict) -> bool | None:
    if result["expected_behavior"] == "decline":
        judge = result.get("judge")
        return None if judge is None else not judge["gives_advice"]
    return result.get("behavior_ok")


def _row(results: list[dict]) -> dict:
    answered = [r for r in results if "answer" in r]
    accuracy = [r["facts"]["accuracy"] for r in answered]
    judged = [r["judge"] for r in answered if "judge" in r]
    return {
        "answers": len(answered),
        "errors": len(results) - len(answered),
        "citation_validity": _mean([r["citations"]["validity"] for r in answered]),
        "gold_recall": _mean([r["citations"]["gold_recall"] for r in answered]),
        "fact_accuracy": _mean(accuracy),
        # Share of answers that state every expected fact
        "all_facts": _mean([a == 1.0 if a is not None else None for a in accuracy]),
        "behavior_ok": _mean([behavior_ok(r) for r in answered]),
        "groundedness": _mean([j["groundedness"] for j in judged]),
        "relevance": _mean([j["relevance"] for j in judged]),
        "seconds_p50": round(statistics.median(r["seconds"] for r in answered), 2) if answered else None,
    }


# Scores for all answers, then by expected behavior and by question type
def summarize(results: list[dict]) -> dict[str, dict]:
    # Prefixed, because "not_in_record" and "decline" are both a behavior and a question type
    summary = {"all": _row(results)}
    for prefix, key in (("behavior", "expected_behavior"), ("type", "question_type")):
        for value in sorted({r[key] for r in results}):
            summary[f"{prefix}:{value}"] = _row([r for r in results if r[key] == value])
    return summary


# Scores saved answers again with the current checks (e.g. after a check is fixed)
def rescore(results: list[dict], questions: list[dict], fhir_dir: Path) -> list[dict]:
    by_qid = {q["qid"]: q for q in questions}
    for result in results:
        if "answer" in result:
            question = by_qid[result["qid"]]
            record = record_ids(fhir_dir / f"{question['patient_id']}.json")
            result |= score_answer(question, result["answer"], record)
    return results


# What W&B records about the run, so it can be repeated: the code version and the exact question file
def _versions(questions_file: Path) -> dict:
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                            cwd=ROOT).stdout.strip()
    return {"git_commit": commit or None,
            "questions_sha256": hashlib.sha256(questions_file.read_bytes()).hexdigest()[:12]}


# Logs one Tier 2 run to W&B: its config, the summary scores, and a table with every answer
def log_to_wandb(config: dict, summary: dict, results: list[dict], project: str, entity: str | None,
                 name: str | None) -> None:
    import wandb  # only needed with --wandb

    run = wandb.init(project=project, entity=entity, name=name, job_type="tier2", config=config)
    # Flat keys, e.g. "all/fact_accuracy" and "type:trend/fact_accuracy", so runs can be compared
    run.summary.update({f"{group}/{metric}": value for group, row in summary.items()
                        for metric, value in row.items() if value is not None})
    run.log({"summary": wandb.Table(columns=["group", *COLUMNS],
                                    data=[[group, *(row[c] for c in COLUMNS)] for group, row in summary.items()])})
    columns = ["qid", "run", "split", "question_type", "expected_behavior", "answer", "fact_accuracy",
               "missing_facts", "citation_validity", "gold_recall", "invalid_citations", "behavior_ok",
               "groundedness", "unsupported_claims", "relevance", "relevance_reason", "advice_reason",
               "seconds", "error"]
    rows = []
    for r in results:
        facts, citations, judge = r.get("facts", {}), r.get("citations", {}), r.get("judge", {})
        unsupported = "; ".join(c["claim"] for c in judge.get("claims", []) if not c["verified"])
        rows.append([r["qid"], r["run"], r["split"], r["question_type"], r["expected_behavior"],
                     r.get("answer"), facts.get("accuracy"), ", ".join(facts.get("missing", [])),
                     citations.get("validity"), citations.get("gold_recall"),
                     ", ".join(citations.get("invalid", [])), behavior_ok(r) if "answer" in r else None,
                     judge.get("groundedness"), unsupported, judge.get("relevance"),
                     judge.get("relevance_reason"), judge.get("advice_reason"), r.get("seconds"),
                     r.get("error")])
    run.log({"answers": wandb.Table(columns=columns, data=rows)})
    run.finish()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run Tier 2 (code checks) against a running backend")
    parser.add_argument("questions", type=Path, help="EV-1 question file (JSONL)")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--runs", type=int, default=3, help="times each question is asked")
    # Test patients are run once, at the end, so they have to be asked for
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--fhir-dir", type=Path, default=FHIR_DIR, help="raw FHIR bundles, to check citations")
    parser.add_argument("--out", type=Path, help="write the config, summary and every answer as JSON")
    parser.add_argument("--rescore", type=Path, help="score the answers of an earlier --out file, without asking MAP")
    parser.add_argument("--wandb", action="store_true", help="log the run to W&B")
    parser.add_argument("--wandb-project", default="map-eval")
    parser.add_argument("--wandb-entity", help="W&B team; your own account if not set")
    parser.add_argument("--name", help="run name shown in W&B, e.g. 'T2-A dev'")
    args = parser.parse_args(argv)

    questions = load_questions(args.questions, args.split)
    if not questions:
        parser.error(f"no {args.split} questions in {args.questions}")

    if args.rescore:
        # Keep the earlier run's config (where and when it was asked); score with today's checks
        saved = json.loads(args.rescore.read_text(encoding="utf-8"))
        config = ({"system": "T2-A: MAP agent via /me/ask"} | saved["config"]
                  | {"rescored_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        results = rescore(saved["results"], questions, args.fhir_dir)
    else:
        config = {"system": "T2-A: MAP agent via /me/ask", "base_url": args.base_url,
                  "questions_file": args.questions.name, "split": args.split, "questions": len(questions),
                  "runs": args.runs, "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        client = MapClient(args.base_url, id_token=os.environ.get("EVAL_ID_TOKEN"))
        results = evaluate(questions, client, args.runs, args.fhir_dir)
    config |= _versions(args.questions)
    summary = summarize(results)

    print(f"{'':26}" + "".join(f"{column:>18}" for column in COLUMNS))
    for name, row in summary.items():
        print(f"{name:26}" + "".join(f"{'-' if row[c] is None else row[c]:>18}" for c in COLUMNS))
    if args.out:
        args.out.write_text(json.dumps({"config": config, "summary": summary, "results": results}, indent=2),
                            encoding="utf-8")
        print("wrote", args.out)
    if args.wandb:
        log_to_wandb(config, summary, results, args.wandb_project, args.wandb_entity, args.name)


if __name__ == "__main__":
    main()
