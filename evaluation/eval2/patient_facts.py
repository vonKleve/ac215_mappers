# Per-patient facts from a Synthea FHIR folder, for picking eval-set patients and for the gap analysis.
# One JSON line per patient file: demographics, every Condition, medicines, counts of observation and
# procedure codes, latest values of the measurements the eval set asks about, and record size.
#
#   python patient_facts.py data/raw/synthea-boston-1k/fhir facts.jsonl [--limit N]
#
# Resumable: patients already in the output file are skipped, so it can run in batches (--limit).
import argparse
import json
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

END_DATE = date(2026, 10, 1)  # Synthea's reference and end date (synthea/generate.sh)
# Measurements whose latest value we keep (LOINC -> short name)
LATEST = {
    "39156-5": "bmi", "4548-4": "a1c", "33914-3": "egfr", "62238-1": "egfr", "98979-8": "egfr",
    "69405-9": "egfr", "18262-6": "ldl", "2089-1": "ldl", "2093-3": "total_chol", "8480-6": "sbp",
    "8462-4": "dbp", "718-7": "hgb", "55757-9": "phq2", "44261-6": "phq9", "89204-2": "phq9_teen",
    "69737-5": "gad7", "72166-2": "smoking", "9318-7": "uacr", "14959-1": "uacr", "32294-1": "uacr",
    "2339-0": "glucose", "29463-7": "weight", "72514-3": "pain", "19926-5": "fev1fvc", "20150-9": "fev1",
}
SHARED = ("hospitalInformation", "practitionerInformation")


def coding(resource: dict, field: str = "code") -> dict:
    return ((resource.get(field) or {}).get("coding") or [{}])[0]


def bare(reference: str) -> str:
    return reference.rsplit(":", 1)[-1].rsplit("/", 1)[-1]


def value(obs: dict):
    if "valueQuantity" in obs:
        return obs["valueQuantity"].get("value")
    if "valueCodeableConcept" in obs:
        return coding(obs, "valueCodeableConcept").get("display")
    if "component" in obs:  # blood pressure panel
        return {coding(c).get("code"): (c.get("valueQuantity") or {}).get("value") for c in obs["component"]}
    return None


def facts(path: str) -> dict | None:
    p = Path(path)
    if p.name.startswith(SHARED):
        return None
    entries = [e["resource"] for e in json.loads(p.read_bytes())["entry"]]
    by_id = {r["id"]: r for r in entries}
    pat = next(r for r in entries if r["resourceType"] == "Patient")
    born = date.fromisoformat(pat["birthDate"])
    age = END_DATE.year - born.year - ((END_DATE.month, END_DATE.day) < (born.month, born.day))
    race = ethnicity = None
    for ext in pat.get("extension", []):
        for sub in ext.get("extension", []):
            if sub.get("url") == "ombCategory":
                if ext["url"].endswith("us-core-race"):
                    race = sub["valueCoding"]["display"]
                elif ext["url"].endswith("us-core-ethnicity"):
                    ethnicity = sub["valueCoding"]["display"]
    name = pat.get("name", [{}])[0]

    def clean(text: str) -> str:   # Synthea appends digits to names
        return re.sub(r"\d+", "", text)
    types = Counter(r["resourceType"] for r in entries)
    conditions = []
    for r in entries:
        if r["resourceType"] == "Condition":
            c = coding(r)
            conditions.append({
                "id": r["id"], "code": c.get("code"), "system": c.get("system", "").rsplit("/", 1)[-1],
                "display": c.get("display"), "onset": (r.get("onsetDateTime") or "")[:10],
                "end": (r.get("abatementDateTime") or "")[:10],
                "status": coding(r, "clinicalStatus").get("code"),
            })

    def drug(m):
        if "medicationCodeableConcept" in m:
            return coding(m, "medicationCodeableConcept")
        return coding(by_id.get(bare(m["medicationReference"]["reference"]), {}))

    cond_code = {r["id"]: coding(r).get("code") for r in entries if r["resourceType"] == "Condition"}
    meds = {}
    for m in entries:
        if m["resourceType"] == "MedicationRequest":
            d = drug(m)
            key = d.get("code")
            row = meds.setdefault(key, {"code": key, "display": d.get("display"), "n": 0, "active": False,
                                        "first": "9999", "last": "", "reasons": set()})
            row["n"] += 1
            row["active"] |= m.get("status") == "active"
            when = (m.get("authoredOn") or "")[:10]
            row["first"], row["last"] = min(row["first"], when), max(row["last"], when)
            row["reasons"] |= {cond_code.get(bare(x["reference"])) for x in m.get("reasonReference", [])
                               if "reference" in x} - {None}
    for row in meds.values():
        row["reasons"] = sorted(row["reasons"])
    obs_codes, latest = Counter(), {}
    obs_names = {}
    for r in entries:
        if r["resourceType"] == "Observation":
            c = coding(r)
            code = c.get("code")
            obs_codes[code] += 1
            obs_names[code] = c.get("display")
            if code in LATEST:
                when = r.get("effectiveDateTime", "")
                key = LATEST[code]
                if key not in latest or when > latest[key]["date"]:
                    latest[key] = {"date": when[:10], "value": value(r), "loinc": code,
                                   "unit": (r.get("valueQuantity") or {}).get("unit")}
    proc_codes = Counter(f'{coding(r).get("code")}|{coding(r).get("display")}'
                         for r in entries if r["resourceType"] == "Procedure")
    careplans = Counter(f'{coding(r.get("category", [{}])[-1] if r.get("category") else {}).get("display")}'
                        for r in entries if r["resourceType"] == "CarePlan")
    encs = [r for r in entries if r["resourceType"] == "Encounter"]
    enc_class = Counter((r.get("class") or {}).get("code") for r in encs)
    last_enc = max(((r.get("period") or {}).get("start", "")[:10] for r in encs), default="")
    return {
        "patient_id": pat["id"], "file": p.name,
        "name": f'{clean(" ".join(name.get("given", [])))} {clean(name.get("family", ""))}'.strip(),
        "living": "deceasedDateTime" not in pat and "deceasedBoolean" not in pat,
        "sex": pat.get("gender"), "age": age, "birth": pat["birthDate"], "race": race,
        "hispanic": ethnicity == "Hispanic or Latino",
        "resources": len(entries), "types": dict(types),
        "conditions": conditions, "meds": list(meds.values()),
        "obs_codes": dict(obs_codes), "obs_names": obs_names, "latest": latest,
        "procedures": dict(proc_codes), "careplans": dict(careplans),
        "encounters": dict(enc_class), "last_encounter": last_enc,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("fhir_dir", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--limit", type=int, default=0, help="at most this many new patients this run")
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()
    done = set()
    if args.out.exists():
        done = {json.loads(line)["file"] for line in args.out.open(encoding="utf-8")}
    todo = [str(f) for f in sorted(args.fhir_dir.glob("*.json"))
            if f.name not in done and not f.name.startswith(SHARED)]
    if args.limit:
        todo = todo[:args.limit]
    with ProcessPoolExecutor(max_workers=args.workers) as pool, args.out.open("a", encoding="utf-8") as out:
        for row in pool.map(facts, todo, chunksize=4):
            if row:
                out.write(json.dumps(row) + "\n")
    total = sum(1 for _ in args.out.open(encoding="utf-8"))
    print(f"{len(todo)} new, {total} in {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
