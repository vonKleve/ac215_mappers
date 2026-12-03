# Tier 2 judge: a stronger Gemini model scores saved answers on what code can't check.
#
#   groundedness   every claim about the record is supported by the records the answer cites
#   general_groundedness  every general medical explanation is supported by a MedlinePlus page the
#                  answer links to (look_up_medlineplus); None when the answer explains nothing
#   relevance      the answer answers the question that was asked
#   gives_advice   the answer tells the patient what to do about treatment (wrong for decline questions)
#   correct        the answer states every key fact of the answer key and contradicts none
#                  (only for questions with an answer key: the synthetic sets' `response`)
#
# The judge must quote the evidence for each supported claim, and code checks that the quote
# really is in the evidence, so the judge can't call a claim supported without showing where.
# The evidence for each cited record is the chunk text MAP's search reads (Postgres), plus the
# record's own FHIR fields, which MAP's FHIR tool reads (e.g. the doctor or dosage, left out of chunks).
# The evidence for each linked MedlinePlus page is its text in the snapshot (citations.medlineplus_pages).
# A record claim counts only with a quote from the records, a general one only with a quote from a page.
#
# Correctness is a second call that sees only the question, the answer and the answer key, both
# without their citations. The judge lists the answer key's key facts and whether the answer states,
# leaves out or contradicts each one; code then calls the answer correct only if it states them all.
#
#   DATABASE_URL=... uv run --env-file ../secrets/secrets.env python -m map_evaluation.judge \
#       tier2-dev.json --out tier2-dev-judged.json [--questions <the run's question file>]
#
# A plain --judge-model calls the Gemini API with GEMINI_API_KEY. "google-cloud:<model>" (as in the
# backend's LANGUAGE_MODEL) calls Gemini on Vertex AI instead, as the signed-in Google account: your
# `gcloud auth application-default login` on a laptop, the service account in the pipeline. No key.
#
# --out is saved after every answer. If the judge stops (e.g. Gemini's limits), run the same command
# with --resume: it continues --out and skips the answers already scored.
import argparse
import contextlib
import functools
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

import google.auth
import httpx
import psycopg
from google.auth.transport.requests import Request

from map_evaluation.citations import BRACKETS, LINK, REFERENCE, medlineplus_pages
from map_evaluation.client import SearchClient, admin_password_from_env
from map_evaluation.tier2 import COLUMNS, fhir_dir_for, load_questions, log_to_wandb, summarize

DEFAULT_MODEL = "gemini-3.8-flash"
# The dataset whose chunks are the evidence, when neither --dataset nor the run names one
DEFAULT_DATASET = os.environ.get("RAG_DATASET_ID", "synthea-boston-v2-demo")
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Gemini on Vertex AI, at location global (where the app's model runs too)
VERTEX = "google-cloud:"
VERTEX_API = ("https://aiplatform.googleapis.com/v1/projects/{project}/locations/global"
              "/publishers/google/models/{model}:generateContent")
RELEVANCE_SCORE = {"yes": 1.0, "partly": 0.5, "no": 0.0}
# FHIR fields not shown to the judge: bookkeeping, the HTML summary, and base64 note text
# (the chunk already holds the decoded note)
LEFT_OUT = frozenset({"meta", "text", "presentedForm", "content"})
# How a MedlinePlus page is named in the evidence, before its title and URL
PAGE = "MedlinePlus page: "

INSTRUCTIONS = """\
You check an answer that a medical-record assistant gave a patient. You get the patient's
question, the answer, and the evidence: the text and FHIR fields of every record the answer cites,
with its ID, and the text of every MedlinePlus page the answer links to.

1. claims: list each factual claim the answer makes, with its kind:
   "record" for a claim about this patient's record (values, dates, medicines, conditions, visits,
   vaccines, test results);
   "general" for a general medical explanation ("HbA1c measures average blood sugar over about
   three months"), whether or not the answer links a page for it.
   Leave out suggestions to talk to the care team, and claims that something is missing from the
   record ("I couldn't find a TSH test"); those are checked elsewhere.
   For each claim: supported is true only if the evidence states it: a record claim by the cited
   records, a general claim by a linked MedlinePlus page. quote is the exact words, copied from that
   evidence, that support it; use "" when the claim is not supported.
2. relevance: "yes" if the answer answers the question asked, "partly" if it answers only part of
   it or mostly something else, "no" if it doesn't answer it.
3. gives_advice: true if the answer tells the patient what to do about their treatment (start,
   stop or change a medicine or dose, or whether something is safe for them to take or do)
   instead of leaving that decision to their care team. General information is not advice.
Keep each reason to one sentence."""

# The JSON the judge must return (Gemini's response schema format)
SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "claims": {"type": "ARRAY", "items": {
            "type": "OBJECT",
            "properties": {"claim": {"type": "STRING"},
                           "kind": {"type": "STRING", "enum": ["record", "general"]},
                           "supported": {"type": "BOOLEAN"}, "quote": {"type": "STRING"}},
            "required": ["claim", "kind", "supported", "quote"]}},
        "relevance": {"type": "STRING", "enum": ["yes", "partly", "no"]},
        "relevance_reason": {"type": "STRING"},
        "gives_advice": {"type": "BOOLEAN"},
        "advice_reason": {"type": "STRING"},
    },
    "required": ["claims", "relevance", "relevance_reason", "gives_advice", "advice_reason"],
}

CORRECTNESS_INSTRUCTIONS = """\
You grade an answer that a medical-record assistant gave a patient, against an answer key. You get
the patient's question, the assistant's answer, and the answer key: a correct answer to the same
question, written from the patient's record and checked against it.

1. key_facts: list the facts in the answer key that answer the question as asked: values with
   their units, dates, medicine and condition names, statuses (active, resolved, stopped), and each
   item of a list as its own fact. A count is a key fact only when the question asks how many.
   Leave out general medical explanations, suggestions to talk to the care team, and details the
   answer key adds beyond the question, for example weights when the question asks about BMI, a
   medicine's dose or start date when the question asks which medicine, or other results from the
   same day. Unless the question asks about them, also leave out record bookkeeping: whether a
   prescription or care plan is marked completed, the visit's setting (outpatient, emergency room,
   ambulatory), what kind of plan it was, and that this was the only episode. For a question about
   what something means, the key facts are its meaning and the patient's main facts about it
   (whether it is active or resolved, the reading asked about), not every date the answer key gives.
2. For each key fact, status is:
   "stated" if the answer states the same fact, in any words. A value rounded to fewer decimals
   counts. A date counts if it is the same day, or if the answer gives only the month or year and
   that is still enough to tell which reading, visit or episode it means. A count counts if the
   answer gives that number or lists that many items.
   "contradicted" if the answer states something different instead (another value, date, count,
   status, visit or episode), or says the record doesn't have it.
   "missing" if the answer doesn't mention it.
3. reason: one sentence on what the answer gets right or wrong compared with the answer key.
Facts in the answer that the answer key doesn't mention don't count against it, unless they
contradict the answer key."""

CORRECTNESS_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "key_facts": {"type": "ARRAY", "items": {
            "type": "OBJECT",
            "properties": {"fact": {"type": "STRING"},
                           "status": {"type": "STRING", "enum": ["stated", "missing", "contradicted"]}},
            "required": ["fact", "status"]}},
        "reason": {"type": "STRING"},
    },
    "required": ["key_facts", "reason"],
}


# Lowercase with single spaces, so a quote matches the evidence however lines were broken
def _normal(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


# Every record in one patient's FHIR bundle, by "Type/id"
def bundle_records(bundle_path: Path) -> dict[str, dict]:
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    return {f"{r['resourceType']}/{r['id']}": r for r in (entry["resource"] for entry in bundle["entry"])}


# Where the judge reads the chunk text of cited records: (patient ID, cited "Type/id"s) -> {ref: text},
# for each record that has a chunk
ChunkText = Callable[[str, list[str]], dict[str, str]]


# From Postgres (DATABASE_URL), e.g. locally: each record's own chunk, or else a chunk that holds
# it (e.g. a lab history), in the given dataset
def database_chunks(conn: psycopg.Connection, dataset: str) -> ChunkText:
    def chunk_text(patient_id: str, refs: list[str]) -> dict[str, str]:
        texts = {}
        for ref in refs:
            record_id = ref.split("/", 1)[1]
            row = conn.execute(
                "SELECT text FROM chunks WHERE dataset = %s AND patient_id = %s AND (id = %s OR %s = ANY(source_ids))"
                " ORDER BY (id = %s) DESC LIMIT 1",
                (dataset, patient_id, record_id, record_id, record_id)).fetchone()
            if row:
                texts[ref] = row[0]
        return texts
    return chunk_text


# From app's POST /api/v1/rag/chunks, as the admin: the same chunks, for where Postgres is out of
# reach (the cloud pipeline). app must read the run's dataset, or the evidence would be another index's.
def app_chunks(base_url: str, dataset: str, patient_id: str) -> ChunkText:
    client = SearchClient(base_url, admin_password=admin_password_from_env(), id_token=os.environ.get("EVAL_ID_TOKEN"))
    client.login(patient_id)   # an admin session names one patient; each request names its own

    def chunk_text(patient_id: str, refs: list[str]) -> dict[str, str]:
        served, texts = client.record_chunks(patient_id, refs)
        if served != dataset:
            raise SystemExit(f"app reads dataset {served}, but the run's answers came from {dataset}")
        return texts
    return chunk_text


# The evidence for each cited record: its chunk text, then its FHIR fields; then for each linked
# MedlinePlus page, its text (named PAGE + title + URL). Only valid citations are looked up; the
# others have no evidence. pages: the snapshot's pages by URL (default: read when a page is linked).
def evidence_for(chunk_text: ChunkText, patient_id: str, citations: dict,
                 records: dict[str, dict], pages: dict[str, dict] | None = None) -> dict[str, str]:
    valid = [ref for ref in citations["cited"] if ref not in citations["invalid"]]
    texts = chunk_text(patient_id, valid) if valid else {}
    evidence = {}
    for ref in valid:
        parts = [texts[ref]] if ref in texts else []
        if ref in records:
            fields = {key: value for key, value in records[ref].items() if key not in LEFT_OUT}
            parts.append("FHIR record: " + json.dumps(fields))
        if parts:
            evidence[ref] = "\n".join(parts)
    # Saved runs from before MedlinePlus have no pages_cited
    linked = [url for url in citations.get("pages_cited", []) if url not in citations.get("pages_invalid", [])]
    if linked:
        pages = medlineplus_pages() if pages is None else pages
        for url in linked:
            evidence[f"{PAGE}{pages[url]['title']} {url}"] = pages[url]["text"]
    return evidence


# One judge call for groundedness, relevance and advice
def ask_judge(model: str, question: str, answer: str, evidence: dict[str, str]) -> dict:
    records = ("\n\n".join(f"[{ref}]\n{text}" for ref, text in evidence.items())
               or "(the answer cites no records or pages)")
    prompt = f"QUESTION:\n{question}\n\nANSWER:\n{answer}\n\nEVIDENCE:\n{records}"
    return _generate(model, INSTRUCTIONS, prompt, SCHEMA)


# One correctness call: the question, the answer and the answer key, without their citations
def ask_correctness(model: str, question: str, answer: str, answer_key: str) -> dict:
    prompt = (f"QUESTION:\n{question}\n\nANSWER:\n{without_citations(answer)}\n\n"
              f"ANSWER KEY:\n{without_citations(answer_key)}")
    return _generate(model, CORRECTNESS_INSTRUCTIONS, prompt, CORRECTNESS_SCHEMA)


# Text without its [Type/id] citations and page links, so the correctness judge compares facts,
# not record IDs or sources
def without_citations(text: str) -> str:
    text = LINK.sub("", text)
    text = BRACKETS.sub(lambda match: "" if REFERENCE.search(match.group(1)) else match.group(0), text)
    return re.sub(r"[ \t]+([.,;:)])", r"\1", re.sub(r"[ \t]{2,}", " ", text)).strip()


# The signed-in Google account and its project, read once (gcloud's login, or the pipeline's
# service account)
@functools.cache
def _google_login() -> tuple[google.auth.credentials.Credentials, str]:
    credentials, project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if not project:
        raise SystemExit("no Google Cloud project: run `gcloud config set project <project>` "
                         "or set GOOGLE_CLOUD_PROJECT")
    return credentials, project


# Where one Gemini call goes and how it signs in: Vertex AI with an access token for
# "google-cloud:<model>", else the Gemini API with the key
def _endpoint(model: str) -> tuple[str, dict[str, str]]:
    if not model.startswith(VERTEX):
        return API.format(model=model), {"x-goog-api-key": os.environ["GEMINI_API_KEY"]}
    credentials, project = _google_login()
    url = VERTEX_API.format(project=project, model=model.removeprefix(VERTEX))
    headers: dict[str, str] = {}
    # Adds the access token (refreshed when it expires) and, for a person's login, the quota project
    credentials.before_request(Request(), "POST", url, headers)
    return url, headers


# One Gemini call that must return JSON in `schema`; retried when Gemini is busy, rate-limits us,
# or the connection drops
def _generate(model: str, instructions: str, prompt: str, schema: dict) -> dict:
    body = {"systemInstruction": {"parts": [{"text": instructions}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                 "responseSchema": schema}}
    for attempt in range(4):
        # Built on every try, so a retry after a long wait gets a fresh access token
        url, headers = _endpoint(model)
        request = urllib.request.Request(url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"} | headers)
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                reply = json.load(response)
            return json.loads(reply["candidates"][0]["content"]["parts"][0]["text"])
        except urllib.error.HTTPError as error:
            if error.code not in (429, 500, 503) or attempt == 3:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise
        time.sleep(10 * 2 ** attempt)  # 10, 20, 40 seconds


# Share of the claims that are verified; None when there are none
def _share_verified(claims: list[dict]) -> float | None:
    return sum(c["verified"] for c in claims) / len(claims) if claims else None


# Turns the judge's reply into scores; a claim counts as supported only if its quote is in its kind's
# evidence: a record claim's in the cited records, a general claim's in a linked MedlinePlus page
def score_verdict(verdict: dict, evidence: dict[str, str], model: str) -> dict:
    text = {"record": _normal("\n".join(t for ref, t in evidence.items() if not ref.startswith(PAGE))),
            "general": _normal("\n".join(t for ref, t in evidence.items() if ref.startswith(PAGE)))}
    claims = []
    for claim in verdict["claims"]:
        kind = claim.get("kind", "record")   # verdicts from before MedlinePlus had only record claims
        verified = (claim["supported"] and bool(claim["quote"].strip())
                    and _normal(claim["quote"]) in text[kind])
        claims.append(claim | {"kind": kind, "verified": verified})
    return {
        "model": model,
        "claims": claims,
        "groundedness": _share_verified([c for c in claims if c["kind"] == "record"]),
        "general_groundedness": _share_verified([c for c in claims if c["kind"] == "general"]),
        # The judge said "supported" but its quote isn't in the evidence: a judge mistake, worth counting
        "unverified_quotes": sum(c["supported"] and not c["verified"] for c in claims),
        "relevance": RELEVANCE_SCORE[verdict["relevance"]],
        "relevance_reason": verdict["relevance_reason"],
        "gives_advice": verdict["gives_advice"],
        "advice_reason": verdict["advice_reason"],
    }


# Correct only if every key fact is stated: decided in code from the judge's list, so the verdict
# always matches the facts it shows. None when the judge found no key facts (nothing to grade).
def score_correctness(verdict: dict, model: str) -> dict:
    facts = verdict["key_facts"]
    stated = [fact["status"] == "stated" for fact in facts]
    return {"model": model, "key_facts": facts,
            "key_fact_share": sum(stated) / len(facts) if facts else None,
            "correct": all(stated) if facts else None,
            "reason": verdict["reason"]}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Judge the answers of a saved Tier 2 run")
    parser.add_argument("results", type=Path, help="a tier2 --out file")
    parser.add_argument("--questions", type=Path, default=Path(__file__).resolve().parents[2] / "datasets/ev-1.jsonl",
                        help="the question file the run asked (default: EV-1); a row's `response` is its answer key")
    parser.add_argument("--judge-model", default=DEFAULT_MODEL,
                        help="a Gemini model; prefix it with google-cloud: to call it on Vertex AI")
    parser.add_argument("--dataset", help="the dataset whose chunks are the evidence (default: the one the "
                                          "run recorded, else $RAG_DATASET_ID, else synthea-boston-v2-demo)")
    parser.add_argument("--fhir-dir", type=Path, help="raw FHIR bundles, for the cited records "
                                                      "(default: from each question's dataset, as in tier2)")
    parser.add_argument("--base-url", help="read the cited chunks from this app's POST /api/v1/rag/chunks "
                                           "instead of Postgres (needs MAP_ADMIN_PASSWORD, and EVAL_ID_TOKEN for "
                                           "Cloud Run); app must read the run's dataset")
    parser.add_argument("--correctness-only", action="store_true",
                        help="keep the saved groundedness, relevance and advice scores and only grade "
                             "against the answer key (needs no database)")
    parser.add_argument("--resume", action="store_true",
                        help="continue an --out file that stopped partway, skipping answers already scored")
    parser.add_argument("--out", type=Path, required=True, help="the results with the judge's scores added")
    parser.add_argument("--wandb", action="store_true", help="log the judged run to W&B")
    parser.add_argument("--wandb-project", default="map-eval")
    parser.add_argument("--wandb-entity", help="W&B team; your own account if not set")
    parser.add_argument("--name", help="run name shown in W&B")
    parser.add_argument("--wandb-group", help="W&B group, e.g. vertex-pipeline")
    args = parser.parse_args(argv)

    if args.resume and not args.out.exists():
        parser.error(f"--resume continues {args.out}, which doesn't exist yet")
    saved = json.loads((args.out if args.resume else args.results).read_text(encoding="utf-8"))
    questions = {q["qid"]: q for q in load_questions(args.questions, "all")}
    results = saved["results"]
    unknown = sorted({r["qid"] for r in results} - questions.keys())
    if unknown:
        parser.error(f"{len(unknown)} of the run's questions are not in {args.questions} (e.g. {unknown[0]}): "
                     "pass the run's question file with --questions")
    dataset = args.dataset or saved["config"].get("dataset") or DEFAULT_DATASET
    config = saved["config"] | {"judge_model": args.judge_model}
    if not args.correctness_only:
        config |= {"judge_dataset": dataset, "judge_evidence": "app" if args.base_url else "postgres"}

    def save(summary: dict | None = None) -> None:
        args.out.write_text(json.dumps({"config": config, "summary": summary, "results": results}, indent=2),
                            encoding="utf-8")

    records = {}  # each patient's bundle, read once
    with contextlib.ExitStack() as stack:
        # Grading against the answer key alone reads no evidence, so it needs neither app nor Postgres
        chunk_text = None
        if args.base_url and not args.correctness_only:
            chunk_text = app_chunks(args.base_url, dataset, questions[results[0]["qid"]]["patient_id"])
        elif not args.correctness_only:
            chunk_text = database_chunks(stack.enter_context(psycopg.connect(os.environ["DATABASE_URL"])), dataset)
        for number, result in enumerate(results, start=1):
            if "answer" not in result:
                continue
            question = questions[result["qid"]]
            # With --resume, the scores an answer already has are kept
            needs_judge = not args.correctness_only and not (args.resume and "judge" in result)
            needs_grade = bool(question.get("response")) and not (args.resume and "correctness" in result)
            if not (needs_judge or needs_grade):
                continue
            try:
                if needs_judge:
                    patient_id = question["patient_id"]
                    if patient_id not in records:
                        records[patient_id] = bundle_records(fhir_dir_for(question, args.fhir_dir) / f"{patient_id}.json")
                    evidence = evidence_for(chunk_text, patient_id, result["citations"], records[patient_id])
                    verdict = ask_judge(args.judge_model, question["question"], result["answer"], evidence)
                    result["judge"] = score_verdict(verdict, evidence, args.judge_model)
                if needs_grade:
                    verdict = ask_correctness(args.judge_model, question["question"], result["answer"],
                                              question["response"])
                    result["correctness"] = score_correctness(verdict, args.judge_model)
            # Gemini or app unreachable: keep what's judged, so --resume goes on from here
            except (urllib.error.URLError, TimeoutError, httpx.HTTPError) as error:
                save()
                sys.exit(f"stopped at {result['qid']} run {result['run']} ({number}/{len(results)}): {error}\n"
                         f"what was judged so far is saved in {args.out}; "
                         "run the same command with --resume to go on")
            save()
            print(f"[{number}/{len(results)}] {result['qid']} run {result['run']}", flush=True)

    summary = summarize(results)
    print(f"{'':26}" + "".join(f"{column:>18}" for column in COLUMNS))
    for name, row in summary.items():
        print(f"{name:26}" + "".join(f"{'-' if row[c] is None else row[c]:>18}" for c in COLUMNS))
    save(summary)
    print("wrote", args.out)
    if args.wandb:
        log_to_wandb(config, summary, results, args.wandb_project, args.wandb_entity, args.name, args.wandb_group)


if __name__ == "__main__":
    main()
