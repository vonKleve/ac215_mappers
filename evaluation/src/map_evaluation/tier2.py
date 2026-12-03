# Tier 2 runner: asks MAP each question (EV-1 or a synthetic Q&A set) through POST /api/v1/me/ask,
# as the patient would, and scores every answer in code (citations, facts, not_in_record behavior).
# The answers are saved with their scores, so the judge can score them later without asking again.
#
#   uv run python -m map_evaluation.tier2 datasets/ev-1.jsonl --runs 3 --out tier2-dev.json
#
# Before asking, one admin search asks the backend which dataset and embedding model it answers
# from; both are recorded with the run (so runs with different embedders can be told apart), and
# the judge reads the cited chunks from that dataset. Citations are checked against each patient's
# raw FHIR bundle: data/raw/<dataset>/fhir for the synthetic sets (each row names its dataset), or
# synthea-boston-v2 for EV-1; --fhir-dir overrides.
#
# A failed answer (e.g. Gemini busy or rate-limited) is asked again up to --retries times. --out is
# saved after every question, so a run that stops loses nothing: --resume continues the --out file,
# asking only the answers it lacks or that failed (also the way to redo just the failed ones).
#
# Against Cloud Run: set EVAL_ID_TOKEN (from `gcloud auth print-identity-token`) and --base-url.
# --wandb logs the run to W&B (needs WANDB_API_KEY, e.g. `uv run --env-file ../secrets/secrets.env`).
# --rescore scores the answers of an earlier --out file again, without asking MAP.
import argparse
import hashlib
import json
import os
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import httpx

from map_evaluation.citations import record_ids, score_citations
from map_evaluation.client import SearchClient, admin_password_from_env
from map_evaluation.facts import says_not_found, score_facts
from map_evaluation.tracking import git_commit

ROOT = Path(__file__).resolve().parents[3]
FHIR_DIR = ROOT / "data/raw/synthea-boston-v2/fhir"   # EV-1's patients
# Code checks, then the judge's scores (empty until the judge has run, see judge.py). key_facts and
# correct compare the answer with the question's answer key (the synthetic sets' `response`).
# citation_validity counts MedlinePlus page links too; general_groundedness is the share of general
# medical explanations a linked MedlinePlus page supports.
COLUMNS = ("answers", "errors", "citation_validity", "gold_recall", "fact_accuracy", "all_facts",
           "behavior_ok", "groundedness", "general_groundedness", "relevance", "key_facts", "correct",
           "seconds_p50")
# MAP errors worth asking again (model busy or rate-limited, gateway errors), and the waits between tries
RETRY_CODES = frozenset({429, 500, 502, 503, 504})
RETRY_WAITS = (20, 60, 120)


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

    # Signs in as the patient with MAP_PATIENT_PASSWORD, the demo patients' password (the backend's
    # DEMO_PATIENT_PASSWORD); returns a session token that lasts 8 hours
    def login(self, patient_id: str) -> str:
        password = os.environ.get("MAP_PATIENT_PASSWORD")
        if not password:
            raise SystemExit("MAP_PATIENT_PASSWORD is not set: it must hold the backend's "
                             "DEMO_PATIENT_PASSWORD (locally, the value in backend/.env.local-docker)")
        body = {"role": "patient", "patient_id": patient_id, "password": password}
        return self._post("/api/v1/auth/login", body)["token"]

    # Asks one question as a new conversation and returns the answer text
    def ask(self, session: str, question: str) -> str:
        body = {"messages": [{"role": "user", "content": question}]}
        return self._post("/api/v1/me/ask", body, session)["response"]


# EV-1 questions of one split ("all" for both)
def load_questions(path: Path, split: str) -> list[dict]:
    questions = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [q for q in questions if split == "all" or q["split"] == split]


# Where a question's raw FHIR bundles are: data/raw/<dataset>/fhir when the row names its dataset
# (the synthetic sets), else synthea-boston-v2 (EV-1). fhir_dir, when given, overrides both.
def fhir_dir_for(question: dict, fhir_dir: Path | None = None) -> Path:
    if fhir_dir is not None:
        return fhir_dir
    return ROOT / "data/raw" / question["dataset"] / "fhir" if question.get("dataset") else FHIR_DIR


class EmptyIndex(Exception):
    """The backend's index has no records for the patient: MAP would never find anything by search."""


# What the backend answers from, as it reports it (one admin search, as Tier 1 does): its dataset
# and embedding model. The search also loads the embedding model, so no timed answer pays for that.
# An empty search stops the run: the app searches another dataset than the questions' patients are
# in, and MAP would answer from FHIR lookups alone (the first test run did, with the mini index).
def backend_index(search: SearchClient, question: dict) -> dict:
    search.login(question["patient_id"])
    response = search.search(question["question"], question["patient_id"], 1)
    metadata = response.query_metadata
    if not response.evidence:
        raise EmptyIndex(f"the backend's index (dataset {metadata.dataset_id}) has no records for patient "
                         f"{question['patient_id']}. Check RAG_DATASET_ID in backend/.env.local-docker, "
                         "then recreate the app")
    return {"dataset": metadata.dataset_id, "embedder": metadata.embedding_model_id}


# Scores one answer in code; behavior is only checked for not_in_record (decline needs the judge)
def score_answer(question: dict, answer: str, record: frozenset[str]) -> dict:
    citations = score_citations(answer, record, frozenset(question["gold"]["gold_ids"]))
    facts = score_facts(answer, question["question_type"], question["expected_facts"])
    behavior_ok = says_not_found(answer) if question["expected_behavior"] == "not_in_record" else None
    return {"citations": citations.model_dump(), "facts": facts.model_dump(), "behavior_ok": behavior_ok}


# One question, asked again after a failure that may pass (RETRY_CODES, a dropped connection).
# Returns the answer, the seconds the successful try took, and the number of tries.
def _ask(client: MapClient, session: str, question: str, retries: int) -> tuple[str, float, int]:
    for attempt in range(retries + 1):
        start = time.perf_counter()
        try:
            return client.ask(session, question), round(time.perf_counter() - start, 2), attempt + 1
        except urllib.error.HTTPError as error:
            if error.code not in RETRY_CODES or attempt == retries:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries:
                raise
        time.sleep(RETRY_WAITS[min(attempt, len(RETRY_WAITS) - 1)])


# Asks every question `runs` times; answers vary between runs, so the scores are averaged later.
# done: answers kept from an earlier run, by (qid, run), not asked again. save: called with the
# results so far after each question. retries: see _ask.
def evaluate(questions: list[dict], client: MapClient, runs: int, fhir_dir: Path | None = None,
             done: dict | None = None, save=None, retries: int = 0) -> list[dict]:
    done = done or {}
    sessions, records, results = {}, {}, []
    for number, question in enumerate(questions, start=1):
        patient_id = question["patient_id"]
        for run in range(1, runs + 1):
            if (question["qid"], run) in done:
                results.append(done[(question["qid"], run)])
                continue
            if patient_id not in sessions:
                sessions[patient_id] = client.login(patient_id)
                records[patient_id] = record_ids(fhir_dir_for(question, fhir_dir) / f"{patient_id}.json")
            result = {"qid": question["qid"], "run": run, "split": question["split"],
                      "question_type": question["question_type"],
                      "expected_behavior": question["expected_behavior"]}
            try:
                answer, seconds, tries = _ask(client, sessions[patient_id], question["question"], retries)
            except urllib.error.HTTPError as error:
                # Keep going: one failed call shouldn't stop the run
                result["error"] = f"HTTP {error.code}: {error.read().decode(errors='replace')[:300]}"
            except (urllib.error.URLError, TimeoutError) as error:
                result["error"] = str(error)
            else:
                result |= {"answer": answer, "seconds": seconds} | ({"tries": tries} if tries > 1 else {})
                result |= score_answer(question, answer, records[patient_id])
            results.append(result)
        if save:
            save(results)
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
    graded = [r["correctness"] for r in answered if "correctness" in r]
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
        "general_groundedness": _mean([j.get("general_groundedness") for j in judged]),
        "relevance": _mean([j["relevance"] for j in judged]),
        # Against the answer key: share of its key facts the answer states, and share of answers
        # that state them all (correct)
        "key_facts": _mean([g["key_fact_share"] for g in graded]),
        "correct": _mean([g["correct"] for g in graded]),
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
def rescore(results: list[dict], questions: list[dict], fhir_dir: Path | None = None) -> list[dict]:
    by_qid = {q["qid"]: q for q in questions}
    for result in results:
        if "answer" in result:
            question = by_qid[result["qid"]]
            record = record_ids(fhir_dir_for(question, fhir_dir) / f"{question['patient_id']}.json")
            result |= score_answer(question, result["answer"], record)
    return results


# What W&B records about the run, so it can be repeated: the code version and the exact question file
# The code's commit (from git, or MAP_GIT_COMMIT in the evaluation image, which has no git) and the
# question file's hash
def _versions(questions_file: Path) -> dict:
    return {"git_commit": git_commit(),
            "questions_sha256": hashlib.sha256(questions_file.read_bytes()).hexdigest()[:12]}


# Logs one Tier 2 run to W&B: its config, the summary scores, and a table with every answer
def log_to_wandb(config: dict, summary: dict, results: list[dict], project: str, entity: str | None,
                 name: str | None, group: str | None = None) -> None:
    import wandb  # only needed with --wandb

    run = wandb.init(project=project, entity=entity, name=name, group=group, job_type="tier2", config=config)
    # Flat keys, e.g. "all/fact_accuracy" and "type:trend/fact_accuracy", so runs can be compared
    run.summary.update({f"{group}/{metric}": value for group, row in summary.items()
                        for metric, value in row.items() if value is not None})
    run.log({"summary": wandb.Table(columns=["group", *COLUMNS],
                                    data=[[group, *(row[c] for c in COLUMNS)] for group, row in summary.items()])})
    columns = ["qid", "run", "split", "question_type", "expected_behavior", "answer", "fact_accuracy",
               "missing_facts", "citation_validity", "gold_recall", "invalid_citations", "pages_cited",
               "behavior_ok", "groundedness", "general_groundedness", "unsupported_claims", "relevance",
               "relevance_reason", "advice_reason",
               "correct", "key_facts", "key_facts_not_stated", "correct_reason", "seconds", "error"]
    rows = []
    for r in results:
        facts, citations, judge = r.get("facts", {}), r.get("citations", {}), r.get("judge", {})
        graded = r.get("correctness", {})
        unsupported = "; ".join(c["claim"] for c in judge.get("claims", []) if not c["verified"])
        not_stated = "; ".join(f"{f['fact']} ({f['status']})" for f in graded.get("key_facts", [])
                               if f["status"] != "stated")
        rows.append([r["qid"], r["run"], r["split"], r["question_type"], r["expected_behavior"],
                     r.get("answer"), facts.get("accuracy"), ", ".join(facts.get("missing", [])),
                     citations.get("validity"), citations.get("gold_recall"),
                     ", ".join(citations.get("invalid", []) + citations.get("pages_invalid", [])),
                     " ".join(citations.get("pages_cited", [])), behavior_ok(r) if "answer" in r else None,
                     judge.get("groundedness"), judge.get("general_groundedness"), unsupported,
                     judge.get("relevance"),
                     judge.get("relevance_reason"), judge.get("advice_reason"), graded.get("correct"),
                     graded.get("key_fact_share"), not_stated, graded.get("reason"), r.get("seconds"),
                     r.get("error")])
    run.log({"answers": wandb.Table(columns=columns, data=rows)})
    run.finish()


# A run's file: its config, the summary (None while the run is still going) and every answer
def _write(path: Path, config: dict, summary: dict | None, results: list[dict]) -> None:
    path.write_text(json.dumps({"config": config, "summary": summary, "results": results}, indent=2),
                    encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run Tier 2 (code checks) against a running backend")
    parser.add_argument("questions", type=Path, help="EV-1 question file (JSONL)")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--runs", type=int, default=3, help="times each question is asked")
    # Test patients are run once, at the end, so they have to be asked for
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--fhir-dir", type=Path,
                        help="raw FHIR bundles, to check citations (default: data/raw/<the question's "
                             "dataset>/fhir, or synthea-boston-v2 for EV-1)")
    parser.add_argument("--out", type=Path, help="write the config, summary and every answer as JSON")
    parser.add_argument("--rescore", type=Path, help="score the answers of an earlier --out file, without asking MAP")
    parser.add_argument("--retries", type=int, default=2,
                        help="times a failed answer is asked again, after 20 s, then 60 s (default 2)")
    parser.add_argument("--resume", action="store_true",
                        help="continue the --out file: keep its answers, ask only those missing or failed")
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
        id_token = os.environ.get("EVAL_ID_TOKEN")
        try:
            backend = backend_index(SearchClient(args.base_url, admin_password=admin_password_from_env(),
                                                id_token=id_token), questions[0])
        except httpx.HTTPStatusError as error:
            parser.error(f"{error.request.url.path} returned {error.response.status_code}. Is patient "
                         f"{questions[0]['patient_id']} loaded into HAPI, and does the app's RAG_DATASET_ID "
                         "name the dataset you indexed?")
        except EmptyIndex as error:
            parser.error(str(error))
        print(f"backend answers from dataset {backend['dataset']} with {backend['embedder']}")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        done = {}
        if args.resume:
            if not (args.out and args.out.exists()):
                parser.error("--resume continues the --out file of an earlier run; it doesn't exist")
            saved = json.loads(args.out.read_text(encoding="utf-8"))
            asked = {key: saved["config"].get(key) for key in backend}
            if asked != backend:
                parser.error(f"the saved run asked {asked}, but the backend now answers from {backend}")
            config = saved["config"] | {"runs": args.runs, "resumed_at": now}
            done = {(r["qid"], r["run"]): r for r in saved["results"] if "answer" in r}
            print(f"resuming {args.out}: {len(done)} answers kept, asking the rest")
        else:
            config = {"system": "T2-A: MAP agent via /me/ask", "base_url": args.base_url, **backend,
                      "questions_file": f"{args.questions.parent.name}/{args.questions.name}",
                      "split": args.split, "questions": len(questions), "runs": args.runs, "started_at": now}
        client = MapClient(args.base_url, id_token=id_token)
        save = (lambda partial: _write(args.out, config, None, partial)) if args.out else None
        results = evaluate(questions, client, args.runs, args.fhir_dir, done=done, save=save,
                           retries=args.retries)
    config |= _versions(args.questions)
    summary = summarize(results)

    print(f"{'':26}" + "".join(f"{column:>18}" for column in COLUMNS))
    for name, row in summary.items():
        print(f"{name:26}" + "".join(f"{'-' if row[c] is None else row[c]:>18}" for c in COLUMNS))
    if args.out:
        _write(args.out, config, summary, results)
        print("wrote", args.out)
    if args.wandb:
        log_to_wandb(config, summary, results, args.wandb_project, args.wandb_entity, args.name)


if __name__ == "__main__":
    main()
