# Picks eval set v2's patients for coverage: about 2 patients for each common condition or situation
# (COVER), not Boston's proportions, from synthea-boston-1k patients that already have validated
# questions. The 1K test split first; dev patients only for what the test split lacks (DEV_OK).
#
#   python select_coverage.py --facts work/facts-1k.jsonl --questions data/synth-qa/boston-1k/qa.jsonl \
#       --out patients.csv
#
# Greedy and deterministic: each pick is the candidate that fills the most still-open needs, rarest
# first, counting at most CREDITS needs per patient (a patient answers only one new question, so a
# 103-year-old with eight conditions shouldn't "cover" all eight). Ties: test split before dev, then the
# choice that moves sex and race/ethnicity toward Boston, then a hash of the patient ID. When every
# need is filled, the rest of the PATIENTS slots are test patients: first those with an existing
# explanation question (the kind MedlinePlus is for), then for balance.
import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

PATIENTS = 50
CREDITS = 2
MAX_RESOURCES = 4000          # skips the few huge records (cost, and they are rare)
FEMALE = 0.52                 # Boston (QuickFacts, via docs/milestone-3/synthetic-patients.md)
GROUPS = {"Hispanic": 0.193, "White": 0.441, "Black": 0.205 * (1 - 0.193), "Asian": 0.104}
_total = sum(GROUPS.values())
GROUPS = {g: v / _total for g, v in GROUPS.items()}   # "two or more races" left out: Synthea has none

DEPRESSION = {"370143000", "36923009", "35489007"}
CHRONIC = {"59621000", "38341003", "55822004", "13644009", "44054006", "714628002", "162864005", "408512008",
           "195967001", "233678006", "13645005", "185086009", "87433001", "80583007", "414545008", "53741008",
           "271737000", "192127007", "64859006", "82423001", "278860009", "1121000119107", *DEPRESSION}


def active(p: dict, codes: set[str] = frozenset(), pattern: str | None = None, ever: bool = False) -> bool:
    return any((c["code"] in codes or (pattern and re.search(pattern, c["display"] or "", re.IGNORECASE)))
               and (ever or not c["end"]) for c in p["conditions"])


def latest(p: dict, key: str):
    return (p["latest"].get(key) or {}).get("value")


# (label, how many patients, may come from dev, test). Order matters only for the output's labels.
COVER = [
    ("high blood pressure", 2, False, lambda p: active(p, {"59621000", "38341003"})),
    ("high cholesterol", 2, False, lambda p: active(p, {"55822004", "13644009"})),
    ("type 2 diabetes", 2, False, lambda p: active(p, {"44054006"}, r"due to type 2 diabetes")),
    ("prediabetes", 2, False, lambda p: active(p, {"714628002"})),
    ("obesity", 2, False, lambda p: active(p, {"162864005", "408512008"}) and (latest(p, "bmi") or 0) >= 30),
    ("asthma", 2, False, lambda p: active(p, {"195967001", "233678006"})),
    ("COPD", 2, True, lambda p: active(p, {"13645005", "185086009", "87433001"}, r"emphysema|chronic obstructive")),
    ("depression", 2, True, lambda p: active(p, DEPRESSION)),
    ("anxiety", 1, False, lambda p: active(p, {"80583007"})),
    ("chronic kidney disease", 2, False, lambda p: active(p, set(), r"chronic kidney disease|disorder of kidney due")),
    ("coronary heart disease", 2, False, lambda p: active(p, {"414545008", "53741008"})),
    ("stroke (history)", 1, True, lambda p: active(p, {"230690007"}, r"cerebrovascular|stroke", ever=True)),
    ("atrial fibrillation", 1, True, lambda p: active(p, {"49436004"})),
    ("heart failure", 1, True, lambda p: active(p, {"88805009", "84114007"}, r"heart failure")),
    ("anemia", 2, False, lambda p: active(p, {"271737000"}) and latest(p, "hgb") is not None),
    ("cancer", 1, False, lambda p: active(p, set(), r"malignant neoplasm|carcinoma") and not active(p, set(), r"oral|tongue|lip|gum")),
    ("osteoarthritis", 2, False, lambda p: active(p, set(), r"osteoarthritis")),
    ("chronic pain", 2, False, lambda p: active(p, {"82423001", "278860009", "1121000119107"})),
    ("allergies", 2, False, lambda p: active(p, set(), r"allergic rhinitis|allergy to")),
    ("ADHD", 1, False, lambda p: active(p, {"192127007"})),
    ("pregnancy", 1, False, lambda p: active(p, {"72892002"})),
    ("osteoporosis", 1, False, lambda p: active(p, {"64859006"})),
    ("dementia", 1, True, lambda p: active(p, set(), r"alzheimer|dementia")),
    ("hypothyroidism", 1, True, lambda p: active(p, set(), r"hypothyroid")),
    ("PHQ-9 of 10+, no diagnosis", 1, False, lambda p: (latest(p, "phq9") or 0) >= 10 and not active(p, DEPRESSION, ever=True)),
    ("ex-smoker", 1, False, lambda p: "Ex-smoker" in str(latest(p, "smoking"))),
    ("child under 5", 2, False, lambda p: p["age"] < 5),
    ("child 5-17", 2, False, lambda p: 5 <= p["age"] < 18),
    ("65 or older", 4, False, lambda p: p["age"] >= 65),
    ("healthy adult 18-40", 3, False, lambda p: 18 <= p["age"] <= 40
     and not any(c["code"] in CHRONIC and not c["end"] for c in p["conditions"])),
]
NEED = {label: n for label, n, _, _ in COVER}
DEV_OK = {label for label, _, dev, _ in COVER if dev}


def h(pid: str) -> int:
    return int(hashlib.sha256(f"eval2-coverage:{pid}".encode()).hexdigest(), 16)


def group_of(p: dict) -> str:
    if p["hispanic"]:
        return "Hispanic"
    return {"White": "White", "Black or African American": "Black", "Asian": "Asian"}.get(p["race"], "Other")


def imbalance(people: list[dict]) -> float:
    n = len(people) or 1
    return ((sum(p["sex"] == "female" for p in people) / n - FEMALE) ** 2
            + sum((sum(group_of(p) == g for p in people) / n - s) ** 2 for g, s in GROUPS.items()))


def choose(candidates: list[dict], chosen: list[dict], open_needs: Counter, available: Counter) -> tuple[dict, list[str]] | None:
    """The best next pick and the needs it is picked for (at most CREDITS, rarest first)."""
    best = None
    for p in candidates:
        fills = sorted((label for label in p["_labels"] if open_needs[label] > 0),
                       key=lambda label: (available[label], label))
        if p["_split"] == "dev":
            fills = [label for label in fills if label in DEV_OK]   # dev only for the test split's gaps
        fills = fills[:CREDITS]
        if not fills:
            continue
        score = sum(1 / max(available[label], 1) for label in fills)
        key = (-round(score, 9), p["_split"] != "test", round(imbalance(chosen + [p]), 6), h(p["patient_id"]))
        if best is None or key < best[0]:
            best = (key, p, fills)
    return (best[1], best[2]) if best else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--facts", type=Path, required=True, help="patient_facts.py output for synthea-boston-1k")
    ap.add_argument("--questions", type=Path, required=True, help="the 1K set's qa.jsonl (existing questions and splits)")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    existing, split, explains = Counter(), {}, set()
    for line in args.questions.open(encoding="utf-8"):
        q = json.loads(line)
        existing[q["patient_id"]] += 1
        split[q["patient_id"]] = q["split"]
        if q["question_type"] == "explanation":
            explains.add(q["patient_id"])
    pool = []
    for line in args.facts.open(encoding="utf-8"):
        p = json.loads(line)
        if p["living"] and p["patient_id"] in split and p["resources"] <= MAX_RESOURCES:
            p["_split"] = split[p["patient_id"]]
            p["_labels"] = [label for label, _, _, test in COVER if test(p)]
            pool.append(p)
    # How many candidates each need has: rarer needs count more and are filled first
    available = Counter(label for p in pool for label in p["_labels"]
                        if p["_split"] == "test" or label in DEV_OK)
    open_needs, chosen = Counter(NEED), []
    while len(chosen) < PATIENTS:
        pick = choose([p for p in pool if p not in chosen], chosen, open_needs, available)
        if pick is None:
            break
        p, fills = pick
        p["_picked_for"] = fills
        for label in p["_labels"]:   # every need the patient meets counts, not only the credited ones
            open_needs[label] -= 1
        chosen.append(p)
    unmet = {label: n for label, n in open_needs.items() if n > 0}
    while len(chosen) < PATIENTS:   # the rest: test patients for balance
        rest = [p for p in pool if p not in chosen and p["_split"] == "test"]
        if not rest:
            break
        p = min(rest, key=lambda p: (p["patient_id"] not in explains, round(imbalance(chosen + [p]), 6),
                                     h(p["patient_id"])))
        p["_picked_for"] = ["explanation question" if p["patient_id"] in explains else "balance"]
        chosen.append(p)
    fields = ["patient_id", "source_split", "name", "age", "sex", "group", "resources", "existing_questions",
              "picked_for", "also"]
    with args.out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for p in chosen:
            w.writerow({"patient_id": p["patient_id"], "source_split": p["_split"], "name": p["name"], "age": p["age"],
                        "sex": p["sex"], "group": group_of(p), "resources": p["resources"],
                        "existing_questions": existing[p["patient_id"]], "picked_for": "; ".join(p["_picked_for"]),
                        "also": "; ".join(label for label in p["_labels"] if label not in p["_picked_for"])})
    covered = Counter(label for p in chosen for label in p["_labels"])
    print(f"{len(chosen)} patients ({sum(p['_split'] == 'dev' for p in chosen)} from dev) -> {args.out}")
    print("patients per need:", ", ".join(f"{label} {covered[label]}/{n}" for label, n in NEED.items()))
    if unmet:
        print("not filled (no candidate):", unmet)


if __name__ == "__main__":
    main()
