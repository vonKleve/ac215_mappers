# Picks test patients from a generated Synthea dataset and prints their key facts.
#
# Each test patient covers one situation MAP should handle (see ROLES below).
# Patients are picked by fixed rules, and the dataset is reproducible, so the
# same patients are picked on every machine. The facts are read straight from
# the FHIR files, so they can be used to check MAP's answers.
#
# Usage:  python synthea/test_patients.py

import json
import re
import sys
from datetime import date
from pathlib import Path

DATASET_DIR = Path(sys.argv[1] if len(sys.argv) > 1 else "data/raw/synthea-boston-v2")
REFERENCE_DATE = date(2026, 10, 1)   # Synthea's "today" for this dataset (see generate.sh)

# Labs reported for every test patient, by LOINC code.
LDL = "18262-6"
A1C = "4548-4"
BLOOD_PRESSURE = "85354-9"   # one record holding two values: systolic and diastolic
SYSTOLIC, DIASTOLIC = "8480-6", "8462-4"


def age_in_years(born, until):
    return until.year - born.year - ((until.month, until.day) < (born.month, born.day))


def first_display(codeable):
    # The human-readable name of a FHIR code, e.g. "Essential hypertension (disorder)".
    return codeable["coding"][0].get("display", "?")


def read_patient(path):
    # Reads one patient file and returns the facts used to pick and describe test patients.
    entries = [e["resource"] for e in json.loads(path.read_text())["entry"]]
    by_type = {}
    for r in entries:
        by_type.setdefault(r["resourceType"], []).append(r)

    patient = by_type["Patient"][0]
    born = date.fromisoformat(patient["birthDate"])
    died = patient.get("deceasedDateTime", "")[:10] or None
    name = " ".join(patient["name"][0]["given"] + [patient["name"][0]["family"]])

    # Active diagnoses only.
    conditions = sorted({
        first_display(c["code"]).replace(" (disorder)", "")
        for c in by_type.get("Condition", [])
        if c["clinicalStatus"]["coding"][0]["code"] == "active"
        and first_display(c["code"]).endswith("(disorder)")
    })

    # Active prescriptions. Some point to a separate Medication record for the drug name.
    medication_names = {m["id"]: first_display(m["code"]) for m in by_type.get("Medication", [])}
    medications = set()
    for m in by_type.get("MedicationRequest", []):
        if m["status"] != "active":
            continue
        if "medicationCodeableConcept" in m:
            medications.add(first_display(m["medicationCodeableConcept"]))
        else:
            ref_id = m["medicationReference"]["reference"].split(":")[-1]   # "urn:uuid:<id>" -> "<id>"
            medications.add(medication_names.get(ref_id, "(unknown medication)"))

    # Lab histories as (date, value) pairs, oldest first. Blood pressure stores
    # systolic and diastolic as "components" inside one record.
    ldl, a1c, bp = [], [], []
    for o in by_type.get("Observation", []):
        code = o["code"]["coding"][0]["code"]
        when = o.get("effectiveDateTime", "")[:10]
        if code in (LDL, A1C) and "valueQuantity" in o:
            (ldl if code == LDL else a1c).append((when, o["valueQuantity"]["value"]))
        elif code == BLOOD_PRESSURE:
            values = {c["code"]["coding"][0]["code"]: c["valueQuantity"]["value"]
                      for c in o.get("component", []) if "valueQuantity" in c}
            if SYSTOLIC in values and DIASTOLIC in values:
                bp.append((when, f"{values[SYSTOLIC]:g}/{values[DIASTOLIC]:g}"))

    return {
        "id": path.stem,
        "name": re.sub(r"\d+", "", name),    # Synthea adds digits to names; drop them for reading
        "sex": patient["gender"],
        "born": born.isoformat(),
        "died": died,
        "age": age_in_years(born, date.fromisoformat(died) if died else REFERENCE_DATE),
        "records": sum(len(v) for k, v in by_type.items()
                       if k not in ("Claim", "ExplanationOfBenefit", "Provenance")),
        "conditions": conditions,
        "medications": sorted(medications),
        "ldl": sorted(ldl), "a1c": sorted(a1c), "bp": sorted(bp),
    }


def history(name, unit, readings):
    # One line summarizing a lab history: count, first and latest reading.
    if not readings:
        return f"   {name}: no readings"
    (d1, v1), (d2, v2) = readings[0], readings[-1]
    return f"   {name}: {len(readings)} readings, first {v1} {unit} ({d1}), latest {v2} {unit} ({d2})"


# ---------------------------------------------------------------------------
# Read every patient (skipping the 2 shared files: hospitals and doctors).
# ---------------------------------------------------------------------------
patients = [read_patient(p) for p in sorted(DATASET_DIR.glob("fhir/*.json"))
            if not p.name.startswith(("hospitalInformation", "practitionerInformation"))]
living = [p for p in patients if not p["died"]]

# ---------------------------------------------------------------------------
# Pick one patient per role. Each rule sorts candidates, then takes the first one
# not already picked. Ties are broken by patient ID, so the result never varies.
# ---------------------------------------------------------------------------
CHRONIC = ("hypertension", "heart disease", "hyperlipidemia", "diabetes")
ROLES = [
    # A typical trend: enough readings to see a change, but not an extreme record.
    ("Trend", "living adult with 5-20 LDL readings (the most within that range)",
     sorted([p for p in living if p["age"] >= 18 and 5 <= len(p["ldl"]) <= 20],
            key=lambda p: (-len(p["ldl"]), p["id"]))),
    # Listed early so the biggest record goes to this stress-test role.
    ("Large", "patient with the most records (stress test: long history, slow to load)",
     sorted(patients, key=lambda p: (-p["records"], p["id"]))),
    ("Chronic", "living patient with a chronic heart/metabolic diagnosis and the most active medications",
     sorted([p for p in living if any(c in " ".join(p["conditions"]).lower() for c in CHRONIC)],
            key=lambda p: (-len(p["medications"]), p["id"]))),
    ("Child", "living child (under 18) with the most records",
     sorted([p for p in living if p["age"] < 18], key=lambda p: (-p["records"], p["id"]))),
    ("Sparse", "patient with the fewest records",
     sorted(patients, key=lambda p: (p["records"], p["id"]))),
    ("Deceased", "deceased patient with the most records",
     sorted([p for p in patients if p["died"]], key=lambda p: (-p["records"], p["id"]))),
]

picked = set()
print(f"Test patients in {DATASET_DIR}\n")
for role, rule, candidates in ROLES:
    p = next((c for c in candidates if c["id"] not in picked), None)
    if p is None:   # small datasets may have no patient left for a role (e.g. nobody died)
        print(f"{role.upper()}: {rule}\n   none in this dataset\n")
        continue
    picked.add(p["id"])
    status = f"died {p['died']} (age {p['age']})" if p["died"] else f"age {p['age']}"
    print(f"{role.upper()}: {rule}")
    print(f"   {p['name']}, {p['sex']}, born {p['born']}, {status}")
    print(f"   Patient ID: {p['id']}")
    print(f"   Records: {p['records']}")
    print(f"   Active conditions: {', '.join(p['conditions']) or 'none'}")
    print(f"   Active medications: {', '.join(p['medications']) or 'none'}")
    print(history("LDL cholesterol", "mg/dL", p["ldl"]))
    print(history("Hemoglobin A1c", "%", p["a1c"]))
    print(history("Blood pressure", "mm[Hg]", p["bp"]))
    print()
