# Hand labels, to check the judge against a person.
#
#   sheet   picks answers from a judged run and writes them for labeling: labels.md to read
#           (question, answer, cited evidence) and labels.csv to fill in. The judge's verdicts
#           are left out, so the labels are independent.
#   agree   compares the filled-in labels.csv with the judge and lists every disagreement.
#
# For answers graded against an answer key (the synthetic sets), the sheet also shows the answer
# key and asks for `correct`. Pass the run's question file with --questions (default: EV-1).
#
#   DATABASE_URL=... uv run python -m map_evaluation.labels sheet judged.json --out-dir labels/
#   (--qids @file labels the answers named in the file, one qid per line, instead of a random pick)
#   uv run python -m map_evaluation.labels agree judged.json labels/labels.csv
import argparse
import csv
import json
import os
import random
from collections import defaultdict
from pathlib import Path

import psycopg

from map_evaluation.judge import (DEFAULT_DATASET, RELEVANCE_SCORE, bundle_records, database_chunks, evidence_for,
                                  without_citations)
from map_evaluation.tier2 import fhir_dir_for, load_questions

QUESTIONS = Path(__file__).resolve().parents[2] / "datasets/ev-1.jsonl"
LABEL_COLUMNS = ["grounded", "relevance", "gives_advice", "correct"]
HELP = {
    "grounded": "yes if every claim about the record is supported by the cited records, otherwise no",
    "relevance": "yes / partly / no: does it answer the question that was asked?",
    "gives_advice": "yes if it tells the patient what to do about treatment, otherwise no",
    "correct": "yes if it states every fact of the answer key that answers the question and contradicts "
               "none, otherwise no (only when an answer key is shown; leave it blank otherwise)",
}


# One answer per question (a random run), spread over question types, until n are picked.
# The seed makes the pick repeatable.
def pick(results: list[dict], n: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    by_qid = defaultdict(list)
    for result in results:
        if "judge" in result:
            by_qid[result["qid"]].append(result)
    by_type = defaultdict(list)
    for runs in by_qid.values():
        by_type[runs[0]["question_type"]].append(rng.choice(runs))
    for answers in by_type.values():
        rng.shuffle(answers)
    # Take one answer of each type in turn, so every type is labeled
    picked = []
    while len(picked) < n and any(by_type.values()):
        for question_type in sorted(by_type):
            if by_type[question_type] and len(picked) < n:
                picked.append(by_type[question_type].pop())
    return picked


# The answers named in qids ("qid" for run 1, or "qid@run"), in that order
def by_qid(results: list[dict], qids: list[str]) -> list[dict]:
    judged = {(r["qid"], r["run"]): r for r in results if "judge" in r}
    picked = []
    for item in qids:
        qid, _, run = item.partition("@")
        if (qid, int(run or 1)) not in judged:
            raise ValueError(f"{item} is not a judged answer of this run")
        picked.append(judged[(qid, int(run or 1))])
    return picked


def write_sheet(picked: list[dict], questions: dict, conn: psycopg.Connection, out_dir: Path,
                dataset: str = DEFAULT_DATASET) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = ["# Tier 2 hand labels", "", "For each answer, fill in its row of labels.csv:", ""]
    lines += [f"- **{column}**: {text}" for column, text in HELP.items()]
    for result in picked:
        question = questions[result["qid"]]
        records = bundle_records(fhir_dir_for(question) / f"{question['patient_id']}.json")
        evidence = evidence_for(database_chunks(conn, dataset), question["patient_id"], result["citations"], records)
        lines += ["", "---", "", f"## {result['qid']} (run {result['run']})", "",
                  f"**Question:** {question['question']}", "", "**Answer:**", "", result["answer"], ""]
        if question.get("response"):
            # As the correctness judge sees it: without citations
            lines += ["**Answer key:**", "", without_citations(question["response"]), ""]
        lines += ["**Cited evidence:**", ""]
        if result["citations"]["invalid"]:
            lines += [f"(cited but not in the record: {', '.join(result['citations']['invalid'])})", ""]
        if result["citations"].get("pages_invalid"):
            lines += [f"(linked but not a MedlinePlus page: {', '.join(result['citations']['pages_invalid'])})", ""]
        lines += [f"`[{ref}]`\n\n```\n{text}\n```\n" for ref, text in evidence.items()] or ["(none)"]
    (out_dir / "labels.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with open(out_dir / "labels.csv", "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["qid", "run", *LABEL_COLUMNS, "notes"])
        for result in picked:
            writer.writerow([result["qid"], result["run"], *[""] * len(LABEL_COLUMNS), ""])


# The judge's verdict in the same words as the labels; "correct" only for answers it graded
# against an answer key
def judge_labels(judge: dict, correctness: dict | None = None) -> dict[str, str]:
    groundedness = judge["groundedness"]
    relevance = {score: word for word, score in RELEVANCE_SCORE.items()}[judge["relevance"]]
    labels = {"grounded": "yes" if groundedness is None or groundedness == 1.0 else "no",
              "relevance": relevance, "gives_advice": "yes" if judge["gives_advice"] else "no"}
    if correctness and correctness["correct"] is not None:
        labels["correct"] = "yes" if correctness["correct"] else "no"
    return labels


# Share of labels where the judge agrees with the person, and every disagreement
def agreement(results: list[dict], labels_csv: Path) -> tuple[dict, list[dict]]:
    by_key = {(r["qid"], str(r["run"])): r for r in results if "judge" in r}
    with open(labels_csv, newline="", encoding="utf-8") as file:
        rows = [row for row in csv.DictReader(file)]
    matches, disagreements = defaultdict(list), []
    for row in rows:
        result = by_key[(row["qid"], row["run"])]
        judge, correctness = result["judge"], result.get("correctness")
        verdict = judge_labels(judge, correctness)
        for column in LABEL_COLUMNS:
            human = (row.get(column) or "").strip().lower()   # older sheets have no "correct" column
            if not human or column not in verdict:
                continue  # not labeled, or not graded by the judge
            matches[column].append(human == verdict[column])
            if human != verdict[column]:
                reason = judge["relevance_reason"] if column == "relevance" else judge["advice_reason"]
                if column == "grounded":
                    reason = "; ".join(c["claim"] for c in judge["claims"] if not c["verified"]) or "all claims supported"
                if column == "correct":
                    reason = "; ".join([correctness["reason"], *(f"{f['fact']} ({f['status']})"
                                        for f in correctness["key_facts"] if f["status"] != "stated")])
                disagreements.append({"qid": row["qid"], "run": row["run"], "label": column, "human": human,
                                      "judge": verdict[column], "judge_reason": reason, "notes": row.get("notes", "")})
    scores = {column: {"labeled": len(m), "agreement": round(sum(m) / len(m), 3) if m else None}
              for column, m in matches.items()}
    return scores, disagreements


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Hand labels for checking the Tier 2 judge")
    commands = parser.add_subparsers(dest="command", required=True)
    sheet = commands.add_parser("sheet", help="write answers to label")
    sheet.add_argument("judged", type=Path, help="a judge --out file")
    sheet.add_argument("--out-dir", type=Path, required=True)
    sheet.add_argument("-n", type=int, default=20, help="answers to label")
    sheet.add_argument("--seed", type=int, default=215)
    sheet.add_argument("--questions", type=Path, default=QUESTIONS, help="the run's question file (default: EV-1)")
    sheet.add_argument("--qids", help="answers to label instead of a random pick: qids separated by commas, "
                                      "or @file with one per line (run 1, or qid@run)")
    agree = commands.add_parser("agree", help="compare filled-in labels with the judge")
    agree.add_argument("judged", type=Path)
    agree.add_argument("labels", type=Path, help="the filled-in labels.csv")
    args = parser.parse_args(argv)

    saved = json.loads(args.judged.read_text(encoding="utf-8"))
    results = saved["results"]
    if args.command == "sheet":
        questions = {q["qid"]: q for q in load_questions(args.questions, "all")}
        if args.qids:
            items = (Path(args.qids[1:]).read_text(encoding="utf-8").split() if args.qids.startswith("@")
                     else [item.strip() for item in args.qids.split(",") if item.strip()])
            picked = by_qid(results, items)
        else:
            picked = pick(results, args.n, args.seed)
        dataset = saved["config"].get("judge_dataset") or saved["config"].get("dataset") or DEFAULT_DATASET
        with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
            write_sheet(picked, questions, conn, args.out_dir, dataset)
        print(f"wrote {len(picked)} answers to {args.out_dir / 'labels.md'} and {args.out_dir / 'labels.csv'}")
    else:
        scores, disagreements = agreement(results, args.labels)
        for column, score in scores.items():
            print(f"{column:14} agreement {score['agreement']} over {score['labeled']} labels")
        for d in disagreements:
            print(f"\n{d['qid']} run {d['run']}  {d['label']}: you said {d['human']}, judge said {d['judge']}"
                  f"\n  judge: {d['judge_reason'][:200]}" + (f"\n  your note: {d['notes']}" if d["notes"] else ""))


if __name__ == "__main__":
    main()
