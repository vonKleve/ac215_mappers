# Summarizes a generated Synthea dataset, to check it is useful for testing MAP.

# Reads every patient file in the dataset folder and prints:
#  1. who the patients are (count, alive/deceased, ages, sex)
#  2. what records they have (resource counts, an estimate of ingestion size)
#  3. which common labs have enough readings to test trends
#  4. the most common diagnoses
#  5. edge cases worth testing (children, deceased, sparse or very large records)

#Usage:  python synthea/profile.py

import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

DATASET_DIR = Path(sys.argv[1] if len(sys.argv) > 1 else "data/raw/synthea-boston-v2")
REFERENCE_DATE = date(2026, 10, 1)   # Synthea's "today" for this dataset (see generate.sh)

# Common labs and vitals patients ask about, by their LOINC code.
# Blood pressure is stored as two "components" inside one record, so it is
# counted by its systolic component code.
KEY_LABS = {
    "2093-3": "Total cholesterol",
    "18262-6": "LDL cholesterol",
    "2085-9": "HDL cholesterol",
    "2571-8": "Triglycerides",
    "4548-4": "Hemoglobin A1c",
    "2339-0": "Glucose",
    "8480-6": "Blood pressure (systolic)",
    "29463-7": "Body weight",
    "39156-5": "BMI",
}
MIN_READINGS = 3   # a trend needs at least this many readings

# Record types ingestion skips (billing and audit)
SKIPPED_TYPES = {"Claim", "ExplanationOfBenefit", "Provenance"}


def age_in_years(born: date, until: date) -> int:
    return until.year - born.year - ((until.month, until.day) < (born.month, born.day))


def lab_codes(observation: dict) -> list:
    # LOINC codes in one Observation: its own code plus any component codes (blood pressure).
    codes = [c["code"] for c in observation["code"]["coding"]]
    for component in observation.get("component", []):
        codes += [c["code"] for c in component["code"]["coding"]]
    return codes


# ---------------------------------------------------------------------------
# Read every patient file and collect what we need per patient.
# ---------------------------------------------------------------------------
patients = []                  # one summary dict per patient
resource_counts = Counter()    # how many records of each type, across everyone
disorders = Counter()          # how many patients have each diagnosis

for path in sorted(DATASET_DIR.glob("fhir/*.json")):
    if path.name.startswith(("hospitalInformation", "practitionerInformation")):
        continue   # shared files: hospitals and doctors, not a patient

    entries = [e["resource"] for e in json.loads(path.read_text())["entry"]]
    patient = next(r for r in entries if r["resourceType"] == "Patient")

    born = date.fromisoformat(patient["birthDate"])
    died = patient.get("deceasedDateTime")
    end = date.fromisoformat(died[:10]) if died else REFERENCE_DATE   # age at death or "today"

    lab_readings = Counter()   # readings per key lab, for this patient
    patient_disorders = set()
    for r in entries:
        resource_counts[r["resourceType"]] += 1
        if r["resourceType"] == "Observation":
            for code in lab_codes(r):
                if code in KEY_LABS:
                    lab_readings[code] += 1
        elif r["resourceType"] == "Condition":
            name = r["code"]["coding"][0]["display"]
            if name.endswith("(disorder)"):   # skip social "findings" like "Full-time employment"
                patient_disorders.add(name.replace(" (disorder)", ""))
    disorders.update(patient_disorders)

    patients.append({
        "id": path.stem,
        "name": " ".join(patient["name"][0]["given"] + [patient["name"][0]["family"]]),
        "sex": patient["gender"],
        "age": age_in_years(born, end),
        "deceased": bool(died),
        "records": sum(1 for r in entries if r["resourceType"] not in SKIPPED_TYPES),
        "notes": sum(1 for r in entries if r["resourceType"] == "DocumentReference"),
        "labs": lab_readings,
        "disorders": len(patient_disorders),
        "mb": path.stat().st_size / 1e6,
    })

# ---------------------------------------------------------------------------
# Print the report.
# ---------------------------------------------------------------------------
n = len(patients)
ages = sorted(p["age"] for p in patients)
print(f"Dataset: {DATASET_DIR}\n")

print("1. PATIENTS")
print(f"   {n} patients: {n - sum(p['deceased'] for p in patients)} living, "
      f"{sum(p['deceased'] for p in patients)} deceased")
print(f"   Sex: {dict(Counter(p['sex'] for p in patients))}")
age_groups = Counter("0-17" if a < 18 else "18-39" if a < 40 else "40-64" if a < 65 else "65+" for a in ages)
print(f"   Age groups: {dict(sorted(age_groups.items()))}   (median age {ages[n // 2]})")

print("\n2. RECORDS")
total_kept = sum(p["records"] for p in patients)
print(f"   Records ingestion will keep (no billing/audit): {total_kept:,} "
      f"(about {total_kept // n:,} per patient)")
print(f"   Clinical notes: {resource_counts['DocumentReference']:,}, "
      f"in {sum(1 for p in patients if p['notes'])} patients")
for rtype in ["Observation", "Encounter", "Condition", "MedicationRequest", "Procedure",
              "Immunization", "AllergyIntolerance", "DiagnosticReport"]:
    print(f"   {rtype:<20} {resource_counts[rtype]:>7,}")
# Ingestion makes about one chunk per kept record and embeds ~50-70 chunks per second.
print(f"   Rough embedding time for ingestion: {total_kept / 60 / 60:.0f}-{total_kept / 50 / 60:.0f} minutes")

print(f"\n3. LAB TRENDS (patients with {MIN_READINGS}+ readings of each lab)")
for code, name in KEY_LABS.items():
    count = sum(1 for p in patients if p["labs"][code] >= MIN_READINGS)
    print(f"   {name:<27} {count:>4} patients")

print("\n4. MOST COMMON DIAGNOSES (patients)")
for name, count in disorders.most_common(15):
    print(f"   {count:>4}  {name}")

print("\n5. EDGE CASES")
children = [p for p in patients if p["age"] < 18]
sparse = sorted(patients, key=lambda p: p["records"])[:3]
large = sorted(patients, key=lambda p: -p["mb"])[:3]
print(f"   Children (<18): {len(children)}")
print(f"   Deceased: {sum(p['deceased'] for p in patients)}")
print("   Fewest records: " + ", ".join(f"{p['name']} ({p['records']})" for p in sparse))
print("   Largest files:  " + ", ".join(f"{p['name']} ({p['mb']:.1f} MB)" for p in large))
