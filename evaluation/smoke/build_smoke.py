"""Build a 5-question Tier 1 smoke test for one demo patient (Rosario Ortiz).

Gold IDs come from the raw Synthea FHIR bundle, never from chunks. The chunks that hold
them come from the search index (Postgres), for MAP's denominator and the best possible
recall. Not the EV-1 dataset: a hand-picked check that the runner works end to end.

    DATABASE_URL=... uv run --project backend python evaluation/smoke/build_smoke.py
"""
import json
import os
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[2]
PATIENT = "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a"
BUNDLE = ROOT / "data/raw/synthea-boston-v2/fhir" / f"{PATIENT}.json"
DATASET = os.environ.get("RAG_DATASET_ID", "synthea-boston-v2-demo")
DATABASE_URL = os.environ["DATABASE_URL"]
OUT = Path(__file__).with_name("smoke-demo.v0.jsonl")

# Social history recorded as active Conditions (decision 7, suggested: leave them out).
# An explicit code list, not a text filter on "(finding)", which would also drop prediabetes.
SOCIAL_HISTORY = {
    "224299000",  # Received higher education
    "422650009",  # Social isolation
    "73595000",   # Stress
    "160903007",  # Full-time employment
    "423315002",  # Limited social contact
    "424393004",  # Reports of violence in the environment
}


def code(resource: dict, field: str = "code") -> str | None:
    return (resource.get(field, {}).get("coding") or [{}])[0].get("code")


def gold_ids(resources: list[dict]) -> dict[str, tuple[str, list[str]]]:
    """question type -> (question, gold IDs)."""
    def of(kind: str) -> list[dict]:
        return [r for r in resources if r["resourceType"] == kind]

    def latest(rows: list[dict], date_field: str) -> list[str]:
        return [max(rows, key=lambda r: r[date_field])["id"]]

    hba1c = [r for r in of("Observation") if code(r) == "4548-4"]
    ldl = [r for r in of("Observation") if code(r) == "18262-6"]
    flu = [r for r in of("Immunization") if code(r, "vaccineCode") == "140"]
    return {
        "latest_value": ("What was my last HbA1c?", latest(hba1c, "effectiveDateTime")),
        "trend": ("How has my LDL cholesterol changed?", [r["id"] for r in ldl]),
        "current_medicines": ("What medicines am I taking now?",
                              [r["id"] for r in of("MedicationRequest") if r["status"] == "active"]),
        "current_conditions": ("What health conditions do I have?",
                               [r["id"] for r in of("Condition")
                                if code(r, "clinicalStatus") == "active" and code(r) not in SOCIAL_HISTORY]),
        "event": ("When was my last flu shot?", latest(flu, "occurrenceDateTime")),
    }


def bare(source_id: str) -> str:
    return source_id.split("/", 1)[-1]   # "Observation/<id>" and "<id>" name the same record


def chunks_holding(conn: psycopg.Connection, ids: list[str]) -> dict[str, list[str]]:
    rows = conn.execute("SELECT id, source_ids FROM chunks WHERE dataset = %s AND patient_id = %s",
                        (DATASET, PATIENT)).fetchall()
    if not rows:
        sys.exit(f"no chunks for patient {PATIENT} in dataset {DATASET}: is the demo indexed?")
    wanted = set(ids)
    held = {chunk_id: sorted(wanted & {bare(s) for s in source_ids}) for chunk_id, source_ids in rows}
    return {chunk_id: ids for chunk_id, ids in held.items() if ids}


def main() -> None:
    resources = [entry["resource"] for entry in json.loads(BUNDLE.read_text(encoding="utf-8"))["entry"]]
    lines = []
    with psycopg.connect(DATABASE_URL) as conn:
        for question_type, (question, ids) in gold_ids(resources).items():
            gold_chunks = chunks_holding(conn, ids)
            lines.append(json.dumps({
                "qid": f"rosario-{question_type}", "question": question, "question_type": question_type,
                "patient_id": PATIENT, "split": "dev",
                "gold": {"gold_ids": sorted(ids), "gold_chunks": gold_chunks},
            }))
            print(f"{question_type:20} {len(ids):3} gold IDs, {len(gold_chunks):3} chunks hold them")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote", OUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
