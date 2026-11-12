# Check assembled Q&A against each patient's whole raw FHIR record, which the seeds only sample:
#  - every citation is a real record of that patient, of the type the tag says;
#  - a "latest" or trend answer cites the newest reading of each test it names, unless the question
#    is about one visit (those show up here too, so read each hit before excluding it);
#  - a "last visit" answer cites the patient's newest visit.
# Real errors go into the run's exclude file (assemble.py --exclude). Nothing is changed here.
#
#   python evaluation/datasets/synth/verify_fhir.py --seeds data/processed/synth-qa/<run>/seeds.jsonl \
#       --qa data/processed/synth-qa/<run>/qa-sonnet.jsonl
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from build_seeds import fhir_dir_of  # noqa: E402

TAG = re.compile(r"\[([A-Za-z]+)/([0-9a-f-]{36})\]")


def code(r: dict) -> str | None:
    return ((r.get("code") or {}).get("coding") or [{}])[0].get("code")


def when(r: dict) -> str:
    return (r.get("effectiveDateTime") or r.get("issued") or "")[:10]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=Path, required=True)
    ap.add_argument("--qa", type=Path, required=True)
    ap.add_argument("--fhir-dir", type=Path, help="default: data/raw/<the seeds' dataset>/fhir")
    args = ap.parse_args()

    seeds = {s["seed_id"]: s for s in map(json.loads, args.seeds.read_text(encoding="utf-8").splitlines()) if s}
    qa = [json.loads(l) for l in args.qa.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not args.fhir_dir:
        args.fhir_dir = fhir_dir_of({s["dataset"] for s in seeds.values()}.pop())
    by_patient = defaultdict(list)
    for q in qa:
        by_patient[q["patient_id"]].append(q)

    stats, issues = Counter(), []
    for pid, questions in sorted(by_patient.items()):
        bundle = json.loads((args.fhir_dir / f"{pid}.json").read_text(encoding="utf-8"))
        res = {e["resource"]["id"]: e["resource"] for e in bundle["entry"]}
        readings = defaultdict(list)
        for r in res.values():
            if r["resourceType"] == "Observation":
                readings[code(r)].append(when(r))
        visits = sorted(e["period"]["start"][:10] for e in res.values() if e["resourceType"] == "Encounter")
        for q in questions:
            qtype, tags = seeds[q["seed_id"]]["question_type"], TAG.findall(q["response"])
            for t, i in tags:
                stats["citations"] += 1
                if i not in res:
                    issues.append((q["qid"], f"cites {t}/{i}, not a record of this patient"))
                elif res[i]["resourceType"] != t:
                    issues.append((q["qid"], f"cites {t}/{i}, which is a {res[i]['resourceType']}"))
            if qtype in ("latest_value", "trend", "measurement_trend"):
                newest = defaultdict(str)
                for t, i in tags:
                    if t == "Observation" and i in res:
                        newest[code(res[i])] = max(newest[code(res[i])], when(res[i]))
                for c, cited in newest.items():
                    stats["tests checked for the newest reading"] += 1
                    if cited < max(readings[c]):
                        issues.append((q["qid"], f"{qtype}: newest reading cited is {cited}, the record has "
                                                 f"{max(readings[c])} -- \"{q['question']}\""))
            if qtype == "last_visit":
                stats["last-visit answers checked"] += 1
                cited = {res[i]["period"]["start"][:10] for t, i in tags if t == "Encounter" and i in res}
                if visits[-1] not in cited:
                    issues.append((q["qid"], f"last_visit: the newest visit, {visits[-1]}, is not cited"))
    print(dict(stats))
    print(f"{len(issues)} to read:")
    for qid, what in issues:
        print(f"  {qid}  {what}")


if __name__ == "__main__":
    main()
