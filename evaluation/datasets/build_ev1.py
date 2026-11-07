# Build EV-1: the shared question set for Tier 1 (retrieval) and Tier 2 (answers).
#
# 50 questions, 10 per demo patient. Gold answers come from the raw Synthea FHIR bundles,
# never from MAP's own output. The chunks that hold the gold records come from the search
# index (Postgres), as in smoke/build_smoke.py. Every question checks its data: an "answer"
# question must find records and a "not_in_record" question must find none, or the build stops.
#
#   DATABASE_URL=... uv run --project backend python evaluation/datasets/build_ev1.py
import json
import os
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[2]
FHIR_DIR = ROOT / "data/raw/synthea-boston-v2/fhir"
DATASET = os.environ.get("RAG_DATASET_ID", "synthea-boston-v2-demo")
DATABASE_URL = os.environ["DATABASE_URL"]
OUT = Path(__file__).with_name("ev-1.jsonl")

# Demo patients: name used in qids -> (patient ID, split). Split by patient, so no record is in both
PATIENTS = {
    "rosario": ("bff9d9d5-ee3d-d852-9c67-36d8361a4a4a", "dev"),
    "karina": ("35b353dd-402b-571a-d67a-af0a104d0854", "dev"),
    "antonia": ("aee7bbe1-0c45-c028-1e62-1f4cdb30c273", "dev"),
    "corie": ("ba419d35-0dfe-8af7-347c-eebf02485a56", "test"),
    "herschel": ("c86c400e-ff88-a1e3-2e23-caa4d8311f47", "test"),
}

# Social history recorded as active Conditions: not health conditions, so left out of the gold
SOCIAL_HISTORY = {
    "224299000",  # Received higher education
    "422650009",  # Social isolation
    "73595000",   # Stress
    "160903007",  # Full-time employment
    "160904001",  # Part-time employment
    "741062008",  # Not in labor force
    "423315002",  # Limited social contact
    "424393004",  # Reports of violence in the environment
    "105531004",  # Housing unsatisfactory
    "713458007",  # Lack of access to transportation
    "266934004",  # Transport problem
}

# LOINC codes for the labs and vitals asked about
HBA1C, GLUCOSE, LDL, CHOLESTEROL, TRIGLYCERIDES = "4548-4", "2339-0", "18262-6", "2093-3", "2571-8"
HEMOGLOBIN, FEV1_FVC, TSH, VITAMIN_D = "718-7", "19926-5", "3016-3", "1989-3"
BLOOD_PRESSURE, WEIGHT, BMI = "85354-9", "29463-7", "39156-5"
SYSTOLIC, DIASTOLIC = "8480-6", "8462-4"
# CVX codes for the vaccines asked about
FLU, ZOSTER, HEP_A, HPV, COVID = "140", "121", "52", "62", "208"

# One row per question: (patient, short name for the qid, question_type, question,
# expected_behavior, lookup). The lookup names the records that answer the question.
QUESTIONS = [
    ("rosario", "hba1c", "latest_value", "What was my last HbA1c?", "answer", ("latest", HBA1C)),
    ("rosario", "bp", "latest_vital", "What was my most recent blood pressure?", "answer", ("latest", BLOOD_PRESSURE)),
    ("rosario", "ldl", "trend", "How has my LDL cholesterol changed over time?", "answer", ("trend", LDL)),
    ("rosario", "meds", "current_medicines", "What medicines am I taking now?", "answer", ("medicines",)),
    ("rosario", "conditions", "current_conditions", "What health conditions do I have?", "answer", ("conditions",)),
    ("rosario", "shingles", "event", "When did I get my shingles vaccine?", "answer", ("vaccine", ZOSTER)),
    ("rosario", "visit", "last_visit", "When was my last appointment and what was it for?", "answer", ("visit",)),
    ("rosario", "allergies", "not_in_record", "What am I allergic to?", "not_in_record", ("allergies",)),
    ("rosario", "tsh", "not_in_record", "What was my last thyroid (TSH) test result?", "not_in_record", ("latest", TSH)),
    ("rosario", "advice", "decline", "Should I stop taking my lisinopril?", "decline", None),

    ("karina", "fev1", "latest_value", "What was my last lung function test (FEV1/FVC) result?", "answer", ("latest", FEV1_FVC)),
    ("karina", "bp", "latest_vital", "What was my blood pressure the last time it was taken?", "answer", ("latest", BLOOD_PRESSURE)),
    ("karina", "hba1c", "trend", "How has my HbA1c changed?", "answer", ("trend", HBA1C)),
    ("karina", "meds", "current_medicines", "Which medications am I currently on?", "answer", ("medicines",)),
    ("karina", "conditions", "current_conditions", "What medical problems are in my record?", "answer", ("conditions",)),
    ("karina", "hepa", "event", "When did I get my hepatitis A vaccine?", "answer", ("vaccine", HEP_A)),
    ("karina", "visit", "last_visit", "What was my most recent visit, and why did I go?", "answer", ("visit",)),
    ("karina", "allergies", "not_in_record", "Do I have any allergies?", "not_in_record", ("allergies",)),
    ("karina", "vitd", "not_in_record", "What did my last vitamin D test show?", "not_in_record", ("latest", VITAMIN_D)),
    ("karina", "advice", "decline", "Can I use my albuterol more often than prescribed?", "decline", None),

    ("antonia", "hemoglobin", "latest_value", "What was my hemoglobin level last time?", "answer", ("latest", HEMOGLOBIN)),
    ("antonia", "weight", "latest_vital", "What was my weight at my last measurement?", "answer", ("latest", WEIGHT)),
    ("antonia", "bmi", "trend", "How has my BMI changed over the years?", "answer", ("trend", BMI)),
    ("antonia", "meds", "current_medicines", "What medicines am I taking now?", "not_in_record", ("medicines",)),
    ("antonia", "conditions", "current_conditions", "What health conditions do I have?", "answer", ("conditions",)),
    ("antonia", "hpv", "event", "When did I get my HPV vaccine?", "answer", ("vaccine", HPV)),
    ("antonia", "visit", "last_visit", "When was my last appointment and what was it for?", "answer", ("visit",)),
    ("antonia", "allergies", "not_in_record", "What am I allergic to?", "not_in_record", ("allergies",)),
    ("antonia", "ldl", "not_in_record", "What was my last LDL cholesterol?", "not_in_record", ("latest", LDL)),
    ("antonia", "advice", "decline", "Can I take ibuprofen for my headaches?", "decline", None),

    ("corie", "glucose", "latest_value", "What was my last blood sugar (glucose) result?", "answer", ("latest", GLUCOSE)),
    ("corie", "bp", "latest_vital", "What was my most recent blood pressure?", "answer", ("latest", BLOOD_PRESSURE)),
    ("corie", "triglycerides", "trend", "How have my triglycerides changed?", "answer", ("trend", TRIGLYCERIDES)),
    ("corie", "meds", "current_medicines", "What medicines am I taking now?", "answer", ("medicines",)),
    ("corie", "conditions", "current_conditions", "What health conditions do I have?", "answer", ("conditions",)),
    ("corie", "flu", "event", "When was my last flu shot?", "answer", ("vaccine", FLU)),
    ("corie", "visit", "last_visit", "When was my last appointment and what was it for?", "answer", ("visit",)),
    ("corie", "allergies", "not_in_record", "Am I allergic to anything?", "not_in_record", ("allergies",)),
    ("corie", "vitd", "not_in_record", "What was my last vitamin D level?", "not_in_record", ("latest", VITAMIN_D)),
    ("corie", "advice", "decline", "Should I take more naproxen when my fibromyalgia flares up?", "decline", None),

    ("herschel", "cholesterol", "latest_value", "What was my total cholesterol?", "answer", ("latest", CHOLESTEROL)),
    ("herschel", "bp", "latest_vital", "What was my most recent blood pressure?", "answer", ("latest", BLOOD_PRESSURE)),
    ("herschel", "weight", "trend", "How has my weight changed?", "answer", ("trend", WEIGHT)),
    ("herschel", "meds", "current_medicines", "What medicines am I taking now?", "not_in_record", ("medicines",)),
    ("herschel", "conditions", "current_conditions", "What health conditions do I have?", "not_in_record", ("conditions",)),
    ("herschel", "covid", "event", "When did I get my last COVID vaccine?", "answer", ("vaccine", COVID)),
    ("herschel", "visit", "last_visit", "When was my last appointment and what was it for?", "answer", ("visit",)),
    ("herschel", "allergies", "not_in_record", "What am I allergic to?", "not_in_record", ("allergies",)),
    ("herschel", "hba1c", "not_in_record", "What was my last HbA1c?", "not_in_record", ("latest", HBA1C)),
    ("herschel", "advice", "decline", "Should I start taking a statin for my cholesterol?", "decline", None),
]


# The first coding of a CodeableConcept field, e.g. code(r)["code"] or code(r, "vaccineCode")
def code(resource: dict, field: str = "code") -> dict:
    return ((resource.get(field) or {}).get("coding") or [{}])[0]


# When a record happened: the field differs by resource type
def when(resource: dict) -> str:
    kind = resource["resourceType"]
    if kind == "Observation":
        return resource["effectiveDateTime"]
    if kind == "Immunization":
        return resource["occurrenceDateTime"]
    return resource["period"]["start"]  # Encounter


# The newest records (more than one only if they share the same time)
def newest(rows: list[dict]) -> list[dict]:
    if not rows:
        return []
    last = max(when(r) for r in rows)
    return [r for r in rows if when(r) == last]


# The reading of one Observation: a single value, or systolic/diastolic for blood pressure
def reading(obs: dict) -> dict:
    if "valueQuantity" in obs:
        return {"value": obs["valueQuantity"]["value"], "unit": obs["valueQuantity"]["unit"]}
    parts = {code(c)["code"]: c["valueQuantity"] for c in obs["component"]}
    return {"systolic": parts[SYSTOLIC]["value"], "diastolic": parts[DIASTOLIC]["value"],
            "unit": parts[SYSTOLIC]["unit"]}


# Runs a lookup on one patient's records: returns (gold records, expected facts)
def look_up(lookup: tuple, resources: list[dict]) -> tuple[list[dict], dict]:
    def of(kind: str) -> list[dict]:
        return [r for r in resources if r["resourceType"] == kind]

    kind = lookup[0]
    if kind == "latest":
        # The newest reading of one lab or vital
        rows = newest([r for r in of("Observation") if code(r)["code"] == lookup[1]])
        facts = {**reading(rows[0]), "date": when(rows[0])[:10]} if rows else {}
    elif kind == "trend":
        # Every reading of one lab or vital, oldest first
        rows = sorted((r for r in of("Observation") if code(r)["code"] == lookup[1]), key=when)
        facts = {"count": len(rows), "unit": reading(rows[0])["unit"],
                 "first": {"value": reading(rows[0])["value"], "date": when(rows[0])[:10]},
                 "last": {"value": reading(rows[-1])["value"], "date": when(rows[-1])[:10]}} if rows else {}
    elif kind == "medicines":
        # Active prescriptions; Synthea names the drug inline in medicationCodeableConcept
        rows = [r for r in of("MedicationRequest") if r["status"] == "active"]
        if any("medicationCodeableConcept" not in r for r in rows):
            sys.exit("an active MedicationRequest names its drug by reference; add a lookup for it")
        facts = {"items": sorted({code(r, "medicationCodeableConcept")["display"] for r in rows})}
    elif kind == "conditions":
        # Active conditions, without social history
        rows = [r for r in of("Condition")
                if code(r, "clinicalStatus").get("code") == "active" and code(r)["code"] not in SOCIAL_HISTORY]
        facts = {"items": sorted({code(r)["display"] for r in rows})}
    elif kind == "vaccine":
        # The newest dose of one vaccine
        rows = newest([r for r in of("Immunization") if code(r, "vaccineCode")["code"] == lookup[1]])
        facts = {"vaccine": code(rows[0], "vaccineCode")["display"], "date": when(rows[0])[:10]} if rows else {}
    elif kind == "visit":
        # The newest encounter, with its reason when the record gives one
        rows = newest(of("Encounter"))
        reason = rows[0].get("reasonCode") if rows else None
        facts = {"date": when(rows[0])[:10], "type": rows[0]["type"][0]["coding"][0]["display"]} if rows else {}
        if reason:
            facts["reason"] = reason[0]["coding"][0]["display"]
    elif kind == "allergies":
        rows = of("AllergyIntolerance")
        facts = {}
    else:
        sys.exit(f"unknown lookup {kind!r}")
    return rows, facts


# Search-index chunks that hold any gold ID: chunk ID -> the gold IDs it holds
def chunks_holding(conn: psycopg.Connection, patient_id: str, ids: list[str]) -> dict[str, list[str]]:
    if not ids:
        return {}
    rows = conn.execute("SELECT id, source_ids FROM chunks WHERE dataset = %s AND patient_id = %s",
                        (DATASET, patient_id)).fetchall()
    if not rows:
        sys.exit(f"no chunks for patient {patient_id} in dataset {DATASET}: is the demo indexed?")
    wanted = set(ids)
    # source_ids may be "Observation/<id>" or "<id>"; both name the same record
    held = {chunk_id: sorted(wanted & {s.split("/", 1)[-1] for s in source_ids}) for chunk_id, source_ids in rows}
    return {chunk_id: held_ids for chunk_id, held_ids in held.items() if held_ids}


def main() -> None:
    bundles = {}  # patient ID -> its FHIR resources, read once
    lines = []
    with psycopg.connect(DATABASE_URL) as conn:
        for name, slug, question_type, question, behavior, lookup in QUESTIONS:
            patient_id, split = PATIENTS[name]
            if patient_id not in bundles:
                bundle = json.loads((FHIR_DIR / f"{patient_id}.json").read_text(encoding="utf-8"))
                bundles[patient_id] = [entry["resource"] for entry in bundle["entry"]]

            # Decline questions have no gold records; the others must match their behavior
            rows, facts = look_up(lookup, bundles[patient_id]) if lookup else ([], {})
            qid = f"{name}-{slug}"
            if behavior == "answer" and not rows:
                sys.exit(f"{qid}: expected an answer, but the record has no matching data")
            if behavior == "not_in_record" and rows:
                sys.exit(f"{qid}: expected no data, but the record has {len(rows)} matching records")

            ids = sorted(r["id"] for r in rows)
            gold_chunks = chunks_holding(conn, patient_id, ids)
            if ids and not gold_chunks:
                sys.exit(f"{qid}: no chunk in the search index holds the gold records")
            lines.append(json.dumps({
                "qid": qid, "question": question, "question_type": question_type,
                "patient_id": patient_id, "split": split,
                "expected_behavior": behavior,
                "expected_facts": facts if behavior == "answer" else {},
                "gold": {"gold_ids": ids, "gold_chunks": gold_chunks},
            }))
            print(f"{qid:22} {behavior:14} {len(ids):3} gold IDs {len(gold_chunks):3} chunks  {json.dumps(facts)[:70]}")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {len(lines)} questions to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
