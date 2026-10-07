"""Profile the Synthea FHIR bundles in data/synthea/fhir/.

Prints what resource types exist, how much space each takes, which fields they use,
how Observation values are shaped, what the clinical notes look like, and which
patients have the richest histories (good demo candidates).

Usage: uv run python scripts/explore_synthea.py [path/to/fhir_dir]
"""

import base64
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

FHIR_DIR = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent.parent / "data/synthea/fhir"
CODE_FIELDS = ["code", "medicationCodeableConcept", "vaccineCode", "type"]


def first_coding(resource: dict) -> dict | None:
    for field in CODE_FIELDS:
        value = resource.get(field)
        if isinstance(value, list):  # Encounter.type is a list of CodeableConcepts
            value = value[0] if value else None
        if isinstance(value, dict) and value.get("coding"):
            return value["coding"][0]
    return None


def observation_value_shape(obs: dict) -> str:
    for key in obs:
        if key.startswith("value"):
            return key
    return "component" if "component" in obs else "(no value)"


def decode_note(resource: dict) -> str | None:
    attachments = [c.get("attachment", {}) for c in resource.get("content", [])]  # DocumentReference
    attachments += resource.get("presentedForm", [])  # DiagnosticReport
    for att in attachments:
        if att.get("data"):
            return base64.b64decode(att["data"]).decode("utf-8", errors="replace")
    return None


def section(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def main() -> None:
    patient_files = sorted(
        p for p in FHIR_DIR.glob("*.json")
        if not p.name.startswith(("hospitalInformation", "practitionerInformation"))
    )

    type_count = Counter()
    type_bytes = Counter()
    field_count = defaultdict(Counter)       # resourceType -> top-level field -> count
    code_count = defaultdict(Counter)        # resourceType -> (system, code, display) -> count
    obs_shape = Counter()
    obs_category = Counter()
    examples = {}                            # name -> example resource
    ref_formats = Counter()
    notes = []                               # (resourceType, text)
    per_patient = {}

    for path in patient_files:
        bundle = json.loads(path.read_text())
        stats = Counter()
        lab_dates = set()
        ldl_values = 0
        patient_name = path.stem.rsplit("_", 1)[0]

        for entry in bundle["entry"]:
            res = entry["resource"]
            rtype = res["resourceType"]
            type_count[rtype] += 1
            type_bytes[rtype] += len(json.dumps(res))
            stats[rtype] += 1
            field_count[rtype].update(res.keys())

            coding = first_coding(res)
            if coding:
                code_count[rtype][(coding.get("system", "").rsplit("/", 1)[-1], coding.get("code"), coding.get("display"))] += 1

            subject = res.get("subject") or res.get("patient")
            if isinstance(subject, dict) and "reference" in subject:
                ref = subject["reference"]
                ref_formats["urn:uuid:<id>" if ref.startswith("urn:uuid:") else ref.split("/")[0] + "/<id>"] += 1

            if rtype == "Observation":
                shape = observation_value_shape(res)
                obs_shape[shape] += 1
                examples.setdefault(f"Observation with {shape}", res)
                for cat in res.get("category", []):
                    for c in cat.get("coding", []):
                        obs_category[c.get("code")] += 1
                        if c.get("code") == "laboratory":
                            lab_dates.add(res.get("effectiveDateTime", "")[:10])
                display = (coding or {}).get("display", "")
                if "LDL" in display or "Low Density" in display:
                    ldl_values += 1
                    examples.setdefault("LDL Observation", res)
            elif rtype in ("DocumentReference", "DiagnosticReport"):
                text = decode_note(res)
                if text and rtype == "DocumentReference":
                    notes.append(text)
            examples.setdefault(rtype, res)

        per_patient[patient_name] = {
            "MB": round(path.stat().st_size / 1e6, 1),
            "encounters": stats["Encounter"],
            "conditions": stats["Condition"],
            "med_requests": stats["MedicationRequest"],
            "lab_dates": len(lab_dates),
            "ldl_values": ldl_values,
            "deceased": "deceasedDateTime" in bundle["entry"][0]["resource"],
        }

    # ---------------------------------------------------------------- report
    section(f"1. RESOURCE TYPES across {len(patient_files)} patient bundles")
    total_bytes = sum(type_bytes.values())
    print(f"{'resourceType':<28}{'count':>10}{'% of bytes':>12}")
    for rtype, n in type_count.most_common():
        print(f"{rtype:<28}{n:>10}{100 * type_bytes[rtype] / total_bytes:>11.1f}%")

    section("2. FIELDS USED per resource type (% of resources that have the field)")
    for rtype in ["Patient", "Encounter", "Condition", "Observation", "MedicationRequest",
                  "Procedure", "Immunization", "AllergyIntolerance", "DiagnosticReport", "DocumentReference"]:
        if rtype not in type_count:
            continue
        fields = ", ".join(f"{f} {100 * c // type_count[rtype]}%" for f, c in field_count[rtype].most_common()
                           if f not in ("resourceType", "id", "meta"))
        print(f"\n{rtype} ({type_count[rtype]}):\n  {fields}")

    section("3. HOW RECORDS POINT TO THEIR PATIENT (subject/patient reference format)")
    for fmt, n in ref_formats.most_common():
        print(f"  {fmt:<30}{n:>8}")

    section("4. OBSERVATIONS: value shapes and categories")
    print("Value shape:")
    for shape, n in obs_shape.most_common():
        print(f"  {shape:<28}{n:>8}")
    print("Category:")
    for cat, n in obs_category.most_common():
        print(f"  {cat:<28}{n:>8}")

    section("5. TOP CODES per resource type (system | code | display)")
    for rtype in ["Observation", "Condition", "MedicationRequest", "Encounter", "Procedure"]:
        print(f"\n{rtype}:")
        for (system, code, display), n in code_count[rtype].most_common(12):
            print(f"  {n:>6}  {system:<14} {code:<12} {display}")

    section("6. EXAMPLE RESOURCES (trimmed)")
    for name in ["LDL Observation", "Observation with component", "Observation with valueCodeableConcept",
                 "Condition", "MedicationRequest", "Encounter"]:
        if name in examples:
            text = json.dumps(examples[name], indent=2)
            print(f"\n--- {name} ---\n{text[:1500]}{' ...' if len(text) > 1500 else ''}")

    section("7. CLINICAL NOTES (DocumentReference, base64-decoded)")
    if notes:
        lengths = sorted(len(n) for n in notes)
        print(f"{len(notes)} notes; length in chars: min {lengths[0]}, median {lengths[len(lengths) // 2]}, max {lengths[-1]}")
        print(f"\n--- Example note ---\n{notes[len(notes) // 2][:2000]}")

    section("8. PATIENTS ranked by number of distinct lab dates (demo candidates)")
    print(f"{'patient':<34}{'MB':>6}{'enc':>6}{'cond':>6}{'meds':>6}{'labDays':>8}{'LDL':>5}  deceased")
    for name, s in sorted(per_patient.items(), key=lambda kv: -kv[1]["lab_dates"]):
        print(f"{name:<34}{s['MB']:>6}{s['encounters']:>6}{s['conditions']:>6}{s['med_requests']:>6}"
              f"{s['lab_dates']:>8}{s['ldl_values']:>5}  {'yes' if s['deceased'] else ''}")


if __name__ == "__main__":
    main()
