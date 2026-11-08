"""Build the Tier 1 question set for the 20 patients of synthea-boston-v2.

Questions come from templates, never from chunks. Gold IDs come from the raw Synthea FHIR
bundles. The chunks that hold them come from the search index (Postgres), for MAP's
denominator and the best possible recall, so index the dataset first:

    docker compose --profile seed run --rm --no-deps ingestion \\
      python -m cli.ingest all --fhir-dir data/raw/synthea-boston-v2/fhir --dataset synthea-boston-v2
    DATABASE_URL=... uv run python evaluation/datasets/build_questions.py

Writes tier1.<VERSION>.jsonl (scored in Tier 1) and not-in-record.<VERSION>.jsonl (for Tier 2: questions
whose correct answer is that the record has none, so Tier 1 has no gold to score).
Splits by patient: test patients are for the final run only, and stay out of any tuning or training.
"""
import collections
import json
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FHIR_DIR = ROOT / "data/raw/synthea-boston-v2/fhir"
DATASET = os.environ.get("RAG_DATASET_ID", "synthea-boston-v2")
OUT_DIR = Path(__file__).parent
VERSION = "v2"
SEED = 215
TEST_PATIENTS = 6
# The 5 demo patients keep the split of the Tier 2 set (eval/ev-1, build_ev1.py), so a patient
# used to tune Tier 2 is never a Tier 1 test patient, and the other way round
PINNED_SPLIT = {
    "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a": "dev",    # Rosario Ortiz
    "35b353dd-402b-571a-d67a-af0a104d0854": "dev",    # Karina Runolfsson
    "aee7bbe1-0c45-c028-1e62-1f4cdb30c273": "dev",    # Antonia Garibay
    "ba419d35-0dfe-8af7-347c-eebf02485a56": "test",   # Corie Greenholt
    "c86c400e-ff88-a1e3-2e23-caa4d8311f47": "test",   # Herschel Greenfelder
}

# Decision 7: Conditions that record social history or admin, not a health condition. An explicit
# code list, not a text filter on "(finding)", which would also drop prediabetes or chronic pain.
NOT_HEALTH_CONDITIONS = {
    "224299000",  # Received higher education
    "473461003",  # Educated to high school level
    "224295006",  # Only received primary school education
    "160903007",  # Full-time employment
    "160904001",  # Part-time employment
    "73438004",   # Unemployed
    "741062008",  # Not in labor force
    "73595000",   # Stress
    "422650009",  # Social isolation
    "423315002",  # Limited social contact
    "266934004",  # Transport problem
    "713458007",  # Lack of access to transportation
    "105531004",  # Housing unsatisfactory
    "160968000",  # Risk activity involvement
    "424393004",  # Reports of violence in the environment
    "706893006",  # Victim of intimate partner abuse
    "266948004",  # Has a criminal record
    "446654005",  # Refugee
    "314529007",  # Medication review due (an admin reminder)
    "161744009",  # Past pregnancy history of miscarriage (history, not current)
    "267020005",  # History of tubal ligation (history, not current)
}

# (LOINC code, name in the question). Blood pressure is a panel with the readings as components.
LABS = {
    "hba1c": ("4548-4", "HbA1c"),
    "ldl": ("18262-6", "LDL cholesterol"),
    "bmi": ("39156-5", "BMI"),
    "blood_pressure": ("85354-9", "blood pressure"),
}
LATEST_WORDINGS = ["What was my last {name}?", "What is my most recent {name} result?",
                   "What was my {name} at my last check?"]
TREND_WORDINGS = ["How has my {name} changed over time?", "Show me my {name} history.",
                  "Is my {name} going up or down?"]
LIST_WORDINGS = {
    "current_medicines": ["What medicines am I taking now?", "Which medications am I currently on?"],
    "current_conditions": ["What health conditions do I have?", "What are my current diagnoses?"],
}
# (vaccine codes or encounter class, wordings)
EVENTS = {
    "flu_shot": ({"140"}, ["When was my last flu shot?", "When did I last get a flu vaccine?"]),
    "covid_vaccine": ({"207", "208"}, ["When was my last COVID-19 vaccine?", "When did I last get a COVID shot?"]),
    "emergency_visit": ({"EMER"}, ["When was my last emergency room visit?",
                                   "When did I last go to the emergency department?"]),
}
NOT_IN_RECORD = {
    "ldl": "Do I have any cholesterol results?",
    "hba1c": "Have I ever had an HbA1c test?",
    "allergies": "Do I have any allergies?",
}


def code(resource: dict, field: str = "code") -> str | None:
    return (resource.get(field, {}).get("coding") or [{}])[0].get("code")


def bare(source_id: str) -> str:
    return source_id.split("/", 1)[-1]   # "Observation/<id>" and "<id>" name the same record


def latest(rows: list[dict], date_field: str) -> list[str]:
    """Every record on the latest date: same-day readings answer the question equally."""
    last = max(r[date_field] for r in rows)
    return [r["id"] for r in rows if r[date_field] == last]


def patient_questions(patient: dict, resources: list[dict]) -> tuple[list[dict], list[dict]]:
    """(scored questions, not-in-record questions) for one patient, before gold chunks and split."""
    pid = patient["id"]
    by_type = collections.defaultdict(list)
    for r in resources:
        by_type[r["resourceType"]].append(r)
    scored, absent = [], []

    def add(template: str, question_type: str, wordings: list[str], gold: list[str]) -> None:
        for i, wording in enumerate(wordings):
            scored.append({"qid": f"{pid[:8]}-{template}-{i + 1}", "question": wording,
                           "question_type": question_type, "patient_id": pid, "gold_ids": sorted(gold)})

    # One wording per lab question, rotated across patients, so the many lab questions don't
    # outweigh the other types; list and event questions get every wording
    turn = int(pid[:8], 16)
    for lab, (loinc, name) in LABS.items():
        rows = [r for r in by_type["Observation"] if code(r) == loinc]
        if not rows:
            if lab in NOT_IN_RECORD:
                absent.append({"qid": f"{pid[:8]}-no-{lab}", "question": NOT_IN_RECORD[lab],
                               "question_type": "not_in_record", "patient_id": pid})
            continue
        add(f"latest-{lab}", "latest_value",
            [LATEST_WORDINGS[turn % len(LATEST_WORDINGS)].format(name=name)], latest(rows, "effectiveDateTime"))
        if len(rows) >= 2:
            add(f"trend-{lab}", "trend",
                [TREND_WORDINGS[turn % len(TREND_WORDINGS)].format(name=name)], [r["id"] for r in rows])

    medicines = [r["id"] for r in by_type["MedicationRequest"] if r.get("status") == "active"]
    if medicines:
        add("current-medicines", "current_medicines", LIST_WORDINGS["current_medicines"], medicines)
    conditions = [r["id"] for r in by_type["Condition"]
                  if code(r, "clinicalStatus") == "active" and code(r) not in NOT_HEALTH_CONDITIONS]
    if conditions:
        add("current-conditions", "current_conditions", LIST_WORDINGS["current_conditions"], conditions)

    for event, (codes, wordings) in EVENTS.items():
        if event == "emergency_visit":
            rows = [dict(r, date=r["period"]["start"]) for r in by_type["Encounter"]
                    if r.get("class", {}).get("code") in codes]
        else:
            rows = [dict(r, date=r["occurrenceDateTime"]) for r in by_type["Immunization"]
                    if code(r, "vaccineCode") in codes]
        if rows:
            add(event, "event", wordings, latest(rows, "date"))

    if not by_type["AllergyIntolerance"]:
        absent.append({"qid": f"{pid[:8]}-no-allergies", "question": NOT_IN_RECORD["allergies"],
                       "question_type": "not_in_record", "patient_id": pid})
    return scored, absent


def split_patients(sizes: dict[str, int]) -> dict[str, str]:
    """Pinned patients keep their split; the other test patients are one from each band of record
    size among the rest, chosen with a fixed seed, so there are TEST_PATIENTS in all."""
    pinned = {pid: split for pid, split in PINNED_SPLIT.items() if pid in sizes}
    rest = sorted((pid for pid in sizes if pid not in pinned), key=lambda pid: (sizes[pid], pid))
    n = TEST_PATIENTS - sum(split == "test" for split in pinned.values())
    rng = random.Random(SEED)
    bands = [rest[round(i * len(rest) / n):round((i + 1) * len(rest) / n)] for i in range(n)]
    test = {rng.choice(band) for band in bands}
    return pinned | {pid: "test" if pid in test else "dev" for pid in rest}


def chunks_holding(conn, pid: str) -> list[tuple[str, set[str]]]:
    rows = conn.execute("SELECT id, source_ids FROM chunks WHERE dataset = %s AND patient_id = %s",
                        (DATASET, pid)).fetchall()
    return [(chunk_id, {bare(s) for s in source_ids}) for chunk_id, source_ids in rows]


def main() -> None:
    bundles = []
    for path in sorted(FHIR_DIR.glob("*.json")):
        resources = [entry["resource"] for entry in json.loads(path.read_text(encoding="utf-8"))["entry"]]
        patients = [r for r in resources if r["resourceType"] == "Patient"]
        if patients:
            bundles.append((patients[0], resources))
    split = split_patients({p["id"]: len(rs) for p, rs in bundles})

    scored, absent, dropped = [], [], []
    import psycopg   # here, so the tests import this module without the database driver

    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        for patient, resources in bundles:
            pid = patient["id"]
            chunks = chunks_holding(conn, pid)
            if not chunks:
                sys.exit(f"no chunks for patient {pid} in dataset {DATASET}: is it indexed?")
            questions, none = patient_questions(patient, resources)
            for q in questions:
                gold = set(q.pop("gold_ids"))
                gold_chunks = {cid: sorted(held & gold) for cid, held in chunks if held & gold}
                if not gold_chunks:   # no chunk holds the answer: nothing to find, so not a search test
                    dropped.append(q["qid"])
                    continue
                scored.append({**q, "split": split[pid],
                               "gold": {"gold_ids": sorted(gold), "gold_chunks": gold_chunks}})
            absent += [{**q, "split": split[pid], "expected": "not_in_record"} for q in none]

    for name, rows in ((f"tier1.{VERSION}.jsonl", scored), (f"not-in-record.{VERSION}.jsonl", absent)):
        (OUT_DIR / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    counts = collections.Counter((q["question_type"], q["split"]) for q in scored)
    print(f"{len(scored)} scored questions, {len(absent)} not-in-record, dropped {len(dropped)}: {dropped}")
    for question_type in sorted({t for t, _ in counts}):
        print(f"  {question_type:20} dev {counts[question_type, 'dev']:3}   test {counts[question_type, 'test']:3}")
    print("test patients:", sorted(pid for pid, s in split.items() if s == "test"))


if __name__ == "__main__":
    main()
