# Compares two arms of eval set v2 (e.g. baseline vs both-on) from their judged Tier 2 files, paired
# by question: each question's score is averaged over its runs in each arm, then the arms' difference
# is averaged over questions, with a 95% interval from a bootstrap that resamples patients (a patient's
# questions move together, since they share one record).
#
#   python compare_arms.py --questions questions.jsonl --a baseline=judged-baseline-*.json \
#       --b both-on=judged-both-*.json [--out compare.md]
#
# Rows: all questions, then each category, subtype and question source (existing 1K question or new).
# Metrics: the judged run's per-answer scores, links, latency, and from each answer's trace (eval2_run.py
# traces) its tool calls, model calls and tokens.
import argparse
import glob
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path

BOOTSTRAP, SEED = 2000, 215


def behavior(r: dict) -> bool | None:
    """As tier2.behavior_ok: the judge decides decline questions, code the others."""
    if r.get("expected_behavior") == "decline":
        return None if not r.get("judge") else not r["judge"]["gives_advice"]
    return r.get("behavior_ok")


def trace(r: dict, key: str):
    t = r.get("trace")
    return None if not t else t[key]


def calls(r: dict, tool: str) -> int | None:
    t = r.get("trace")
    return None if not t else t["tool_calls"].count(tool)


METRICS = {
    "correct": lambda r: (r.get("correctness") or {}).get("correct"),
    "key_facts": lambda r: (r.get("correctness") or {}).get("key_fact_share"),
    "groundedness": lambda r: (r.get("judge") or {}).get("groundedness"),
    "general_groundedness": lambda r: (r.get("judge") or {}).get("general_groundedness"),
    "relevance": lambda r: (r.get("judge") or {}).get("relevance"),
    "citation_validity": lambda r: (r.get("citations") or {}).get("validity"),
    "fact_accuracy": lambda r: (r.get("facts") or {}).get("accuracy"),
    "behavior_ok": lambda r: behavior(r),
    "links": lambda r: len((r.get("citations") or {}).get("pages_cited", [])) if "answer" in r else None,
    "seconds": lambda r: r.get("seconds"),
    "tool_calls": lambda r: None if not r.get("trace") else len(r["trace"]["tool_calls"]),
    "medlineplus_calls": lambda r: calls(r, "look_up_medlineplus"),
    "condition_calls": lambda r: calls(r, "find_condition_measurements"),
    "model_calls": lambda r: trace(r, "model_calls"),
    "record_pages": lambda r: None if not r.get("trace") else r["trace"].get("record_pages"),
    "input_tokens": lambda r: trace(r, "input_tokens"),
    "output_tokens": lambda r: trace(r, "output_tokens"),
}


def load_arm(patterns: list[str]) -> dict[str, dict[str, list[float]]]:
    """qid -> metric -> one value per answered run, from every file the patterns match."""
    values = defaultdict(lambda: defaultdict(list))
    files = sorted({f for p in patterns for f in glob.glob(p)})
    if not files:
        raise SystemExit(f"no files match {patterns}")
    for f in files:
        for r in json.loads(Path(f).read_text(encoding="utf-8"))["results"]:
            if "answer" not in r:
                continue
            for name, get in METRICS.items():
                v = get(r)
                if v is not None:
                    values[r["qid"]][name].append(float(v))
    return values


def paired(qids: list[str], a: dict, b: dict, metric: str) -> list[tuple[float, float]]:
    out = []
    for q in qids:
        if a[q].get(metric) and b[q].get(metric):
            out.append((statistics.mean(a[q][metric]), statistics.mean(b[q][metric])))
    return out


def interval(by_patient: dict[str, list[tuple[float, float]]]) -> tuple[float, float] | None:
    patients = [p for p, pairs in by_patient.items() if pairs]
    if len(patients) < 2:
        return None
    rng, diffs = random.Random(SEED), []
    for _ in range(BOOTSTRAP):
        sample = [pair for p in rng.choices(patients, k=len(patients)) for pair in by_patient[p]]
        diffs.append(statistics.mean(y - x for x, y in sample))
    diffs.sort()
    return diffs[int(0.025 * BOOTSTRAP)], diffs[int(0.975 * BOOTSTRAP) - 1]


def compare(questions: list[dict], a: dict, b: dict, names: tuple[str, str]) -> list[str]:
    groups = {"all": questions}
    for key in ("category", "subtype", "source"):
        for value in sorted({q.get(key) for q in questions if q.get(key)}):
            groups[f"{key}:{value}"] = [q for q in questions if q.get(key) == value]
    lines = [f"| Group | Metric | Questions | {names[0]} | {names[1]} | Difference | 95% interval |",
             "|---|---|---|---|---|---|---|"]
    for group, qs in groups.items():
        for metric in METRICS:
            by_patient = defaultdict(list)
            for q in qs:
                by_patient[q["patient_id"]] += paired([q["qid"]], a, b, metric)
            pairs = [p for ps in by_patient.values() for p in ps]
            if not pairs:
                continue
            mean_a, mean_b = statistics.mean(x for x, _ in pairs), statistics.mean(y for _, y in pairs)
            ci = interval(by_patient)
            ci_text = f"{ci[0]:+.3f} to {ci[1]:+.3f}" if ci else "-"
            lines.append(f"| {group} | {metric} | {len(pairs)} | {mean_a:.3f} | {mean_b:.3f} | {mean_b - mean_a:+.3f} | {ci_text} |")
    return lines


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", type=Path, required=True)
    ap.add_argument("--a", required=True, help="NAME=GLOB[,GLOB...]: the first arm's judged files, e.g. baseline=out/b-*.json")
    ap.add_argument("--b", required=True, help="the second arm, same form")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    questions = [json.loads(line) for line in args.questions.open(encoding="utf-8") if line.strip()]
    (name_a, pat_a), (name_b, pat_b) = (s.split("=", 1) for s in (args.a, args.b))
    lines = compare(questions, load_arm(pat_a.split(",")), load_arm(pat_b.split(",")), (name_a, name_b))
    text = "\n".join(lines) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
