# Build seeds for synthetic patient Q&A. One seed = one condition of one patient, plus the records
# linked to it, as the search index's chunk text. An LLM writes questions those records answer;
# the gold IDs are the records it cites, so they are known by construction.
#
#   python evaluation/datasets/synth/build_seeds.py --dataset synthea-boston-v1 \
#       --out data/processed/synth-qa/<run>/seeds.jsonl
#
# --dataset reads data/raw/<name>/fhir and data/processed/<name>/chunks.jsonl; --fhir-dir and
# --chunks override them. Later steps read the dataset name from the seeds file.
import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

# EV-1 patients (evaluation/datasets/build_ev1.py): never used for generated data
EV1_PATIENTS = {
    "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a", "35b353dd-402b-571a-d67a-af0a104d0854",
    "aee7bbe1-0c45-c028-1e62-1f4cdb30c273", "ba419d35-0dfe-8af7-347c-eebf02485a56",
    "c86c400e-ff88-a1e3-2e23-caa4d8311f47",
}
# Conditions that are social history, admin flags or visit codes, not health problems
NOT_HEALTH = {
    "314529007", "73595000", "160903007", "160904001", "422650009", "423315002", "741062008",
    "224299000", "73438004", "424393004", "160968000", "266934004", "713458007", "105531004",
    "473461003", "224295006", "446654005", "1187604002", "32911000", "Z01.20", "Z00.00", "R69",
    "160701002", "876882001", "Z01.21", "Z01.818", "Z41.8", "Z40.8", "Z40.09", "Z13.6", "Z13.0", "Z13.89",
    "706893006", "266948004", "361055000", "6525002", "5602001",  # sensitive: partner abuse, criminal record, drug misuse/abuse
}
DENTAL = ("dental", "tooth", "teeth", "gingiv", "periodont", "caries", "accretion", "pulp", "periapical")
OVERLAP = 0.6  # a condition whose visits/meds/labs are mostly another picked condition's is the same event
END_DATE = date(2026, 10, 1)  # Synthea end date in synthea/generate.sh
# Question types and their target share of all questions. Condition seeds (80%) ask about one
# condition; record-wide seeds (20%) ask about the whole record, with the complete answer set
# gathered by code. Weighted toward test results and medicines, what patients use their records
# and portal messages for most (sources in the spec doc).
CONDITION_SHARE = {"latest_value": .12, "current_medicines": .12, "condition_status": .11, "trend": .10,
                   "condition_history": .08, "explanation": .08, "visit": .07, "event": .07, "care_plan": .05}
RECORD_SHARE = {"all_medicines": .06, "all_conditions": .05, "visit_count": .04, "last_visit": .03,
                "measurement_trend": .02}
TYPE_SHARE = CONDITION_SHARE | RECORD_SHARE
RECORD_TARGET = sum(RECORD_SHARE.values())  # share of all questions that are record-wide
RECORD_LIMIT = 25  # a record-wide topic with more records than this is skipped (its answer must cover all)
SERIES_READINGS = 12  # show the newest readings of a long history chunk
NOTE_CHARS = 1200

# Which measurements matter for a condition comes from measurement-map.csv (written by an LLM from
# clinical knowledge, keyed by condition code). Which readings a seed shows comes from the data: the
# readings taken at the condition's own visits for an acute condition, the history for a chronic one.
MEASURE_MAP = Path(__file__).with_name("measurement-map.csv")
DATA = Path(__file__).resolve().parents[3] / "data"  # the repo's data folder


# A dataset's raw FHIR bundles (synthea/generate.sh: <patient-id>.json) and its chunk file (cli.ingest chunk)
def fhir_dir_of(dataset: str) -> Path:
    return DATA / "raw" / dataset / "fhir"


def chunks_of(dataset: str) -> Path:
    return DATA / "processed" / dataset / "chunks.jsonl"
MAX_MEASURES = 6    # kinds of measurement per seed, priority 1 first
ACUTE_READINGS = 2  # newest readings per measurement from an acute condition's visits

# The gap report (map_gaps) checks the map against the data: a measurement the dataset records at a
# condition's visits at least MIN_SHARE of the time and MIN_LIFT times as often as at visits in
# general (over at least MIN_VISITS visits), but which the map doesn't list for that condition, is a
# likely gap. These thresholds only shape the report; they don't decide what goes into a seed.
MIN_VISITS, MIN_SHARE, MIN_LIFT = 3, 0.25, 3.0

REF = re.compile(r"\[([A-Za-z]+)/([0-9a-f-]{36})\]")


def coding(resource: dict, field: str = "code") -> dict:
    return ((resource.get(field) or {}).get("coding") or [{}])[0]


def bare(reference: str) -> str:
    return reference.rsplit(":", 1)[-1].rsplit("/", 1)[-1]


def refs_to(resource: dict, field: str) -> set[str]:
    return {bare(r["reference"]) for r in resource.get(field) or [] if "reference" in r}


TEST_SHARE = 0.10   # share of patients in the test split


def _patient_hash(patient_id: str) -> int:
    return int(hashlib.sha256(patient_id.encode()).hexdigest(), 16)


def test_patients(patient_ids: list[str]) -> set[str]:
    """The test split (map_evaluation's names: test, else dev): TEST_SHARE of the patients, the first
    by (hash % 10, hash). For synthea-boston-1k that is 100 of 1,000: the 91 with hash % 10 == 0 (the
    original rule) come first, then the next 9."""
    n = round(TEST_SHARE * len(patient_ids))
    return set(sorted(patient_ids, key=lambda p: (_patient_hash(p) % 10, _patient_hash(p)))[:n])


# How the patient words the question (prompt.md describes each), drawn per seed by a hash of its ID
# so the set mixes styles evenly and questions of the same type don't all read alike
STYLES = ["short", "plain", "casual", "context"]


def style_of(seed_id: str) -> str:
    return STYLES[int(hashlib.sha256(f"style:{seed_id}".encode()).hexdigest(), 16) % len(STYLES)]


# Why a "context" question is being asked, also drawn by hash: left to itself the LLM gave
# "I'm seeing a new doctor next week" to 401 of 487 such questions
REASONS = ["seeing a new doctor soon", "travelling soon", "a family member asked about it",
           "a form for work, school or insurance", "going over a recent visit", "keeping their own health notes"]


def reason_of(seed_id: str) -> str:
    return REASONS[int(hashlib.sha256(f"reason:{seed_id}".encode()).hexdigest(), 16) % len(REASONS)]


def load_chunks(path: Path, patients: set[str] | None) -> dict[str, list[dict]]:
    by_patient = defaultdict(list)
    with path.open(encoding="utf-8") as f:
        for line in f:
            chunk = json.loads(line)
            if patients is None or chunk["patient_id"] in patients:
                by_patient[chunk["patient_id"]].append(chunk)
    return by_patient


# The measurement map: condition code -> {"condition", "course", "measures": [{"loinc", "name", "role",
# "priority", "source"}]}, measures in the file's order (priority 1 first). Importable for reuse.
def load_measure_map(path: Path = MEASURE_MAP) -> dict[str, dict]:
    out = {}
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            entry = out.setdefault(row["condition_code"],
                                   {"condition": row["condition"], "course": row["course"], "measures": []})
            if row["loinc"]:
                entry["measures"].append({"loinc": row["loinc"], "name": row["measurement"], "role": row["role"],
                                          "priority": int(row["priority"]), "source": row["source"]})
    return out


# For each condition: the observation codes recorded at visits whose reason is that condition far
# more often than at visits in general (at least MIN_SHARE of its visits, MIN_LIFT times the base
# rate, over at least MIN_VISITS visits in the whole dataset), strongest first. Also returns every
# health condition in the dataset (code -> name).
def visit_stats(fhir_dir: Path) -> tuple[dict[str, dict], dict[str, str]]:
    enc_obs, enc_reason, n_enc = defaultdict(set), {}, 0
    obs_names, cond_names, seen = {}, {}, {}
    for f in sorted(fhir_dir.glob("*.json")):
        for entry in json.loads(f.read_text(encoding="utf-8")).get("entry", []):
            r = entry["resource"]
            if r["resourceType"] == "Encounter":
                n_enc += 1
                if r.get("reasonCode"):
                    reason = coding({"code": r["reasonCode"][0]})
                    enc_reason[r["id"]] = reason["code"]
                    cond_names[reason["code"]] = reason.get("display")
            elif r["resourceType"] == "Observation" and "encounter" in r:
                c = coding(r)
                obs_names[c["code"]] = c.get("display")
                enc_obs[bare(r["encounter"]["reference"])].add(c["code"])
            elif r["resourceType"] == "Condition" and coding(r)["code"] not in NOT_HEALTH:
                seen[coding(r)["code"]] = coding(r).get("display")
    base = Counter(c for codes in enc_obs.values() for c in codes)
    by_condition = defaultdict(list)
    for eid, cond in enc_reason.items():
        by_condition[cond].append(enc_obs.get(eid, set()))
    links = {}
    for cond, visits in sorted(by_condition.items()):
        if len(visits) < MIN_VISITS:
            continue
        rows = []
        for c, n in Counter(c for v in visits for c in v).items():
            share = n / len(visits)
            lift = share / (base[c] / n_enc)
            if share >= MIN_SHARE and lift >= MIN_LIFT:
                rows.append({"loinc": c, "name": obs_names.get(c), "share": round(share, 2), "lift": round(lift, 1)})
        rows.sort(key=lambda r: (-r["lift"], -r["share"], r["loinc"]))
        if rows:
            links[cond] = {"condition": cond_names.get(cond), "visits": len(visits), "codes": rows}
    return links, seen


# What the data suggests the map is missing: health conditions in the dataset with no map entry, and
# measurements recorded at a condition's visits (visit_stats) that the map doesn't list for it
def map_gaps(stats: dict[str, dict], measure_map: dict[str, dict], seen: dict[str, str]) -> dict:
    unmapped = [{"condition_code": c, "condition": n} for c, n in sorted(seen.items()) if c not in measure_map]
    missing = []
    for cond, s in sorted(stats.items()):
        mapped = {m["loinc"] for m in measure_map.get(cond, {}).get("measures", [])}
        missing += [{"condition_code": cond, "condition": s["condition"], "visits": s["visits"], **row}
                    for row in s["codes"] if row["loinc"] not in mapped]
    return {"unmapped_conditions": unmapped, "recorded_but_not_mapped": missing}


class Patient:
    def __init__(self, resources: list[dict], chunks: list[dict], measure_map: dict[str, dict] | None = None) -> None:
        self.measures = measure_map or {}
        self.res = {r["id"]: r for r in resources}
        self.of = defaultdict(list)
        for r in resources:
            self.of[r["resourceType"]].append(r)
        self.chunks = {c["id"]: c for c in chunks}
        self.holding = defaultdict(list)  # FHIR ID -> chunk IDs that hold it
        for c in chunks:
            for s in c["source_ids"]:
                self.holding[bare(s)].append(c["id"])
        self.patient = self.of["Patient"][0]

    def item(self, chunk_id: str) -> dict | None:
        chunk = self.chunks.get(chunk_id)
        if chunk is None:
            return None
        text = chunk["text"]
        if chunk_id.startswith("series:"):
            lines = text.split("\n")
            if len(lines) - 1 > SERIES_READINGS:
                text = "\n".join([lines[0] + f" (newest {SERIES_READINGS} shown)"] + lines[-SERIES_READINGS:])
            cites = [f"{t}/{i}" for t, i in REF.findall(text)]
        else:
            if chunk["resource_type"] == "DiagnosticReport":
                # A note's history and social history are boilerplate (and can be sensitive):
                # keep its first line and the assessment and plan
                start = text.find("# Assessment")
                if start > 0:
                    text = text.split("\n", 1)[0] + "\n" + text[start:].strip()
                if len(text) > NOTE_CHARS:
                    text = text[:NOTE_CHARS] + " ..."
            cites = [f"{self.res[bare(s)]['resourceType']}/{bare(s)}" for s in chunk["source_ids"] if bare(s) in self.res]
        return {"chunk_id": chunk_id, "date": chunk.get("date"), "cite": cites, "text": text}

    def first_chunk(self, fhir_id: str) -> str | None:
        ids = self.holding.get(fhir_id, [])
        own = [i for i in ids if not i.startswith("series:")]
        return sorted(own)[0] if own else None

    def header(self) -> dict:
        p = self.patient
        born = date.fromisoformat(p["birthDate"])
        age = END_DATE.year - born.year - ((END_DATE.month, END_DATE.day) < (born.month, born.day))
        name = self.chunks[p["id"]]["text"].split(":", 1)[1].split(",")[0].strip()
        return {"name": name, "gender": p.get("gender"), "age": age, "voice": "parent" if age < 13 else "self"}

    def seed_records(self, instances: list[dict]) -> list[dict]:
        ids = {c["id"] for c in instances}
        code = coding(instances[0])["code"]
        newest = max(instances, key=lambda c: c.get("onsetDateTime", ""))
        picked: list[str] = []

        def add(chunk_id):
            if chunk_id and chunk_id not in picked:
                picked.append(chunk_id)

        def latest(rows, key, n):  # newest row per key, newest n keys
            best = {}
            for r in rows:
                cid = self.first_chunk(r["id"])
                d = (self.chunks.get(cid) or {}).get("date") or ""
                k = key(r)
                if k not in best or d > best[k][0]:
                    best[k] = (d, r)
            return [r for _, r in sorted(best.values(), key=lambda x: x[0], reverse=True)[:n]]

        for c in sorted(instances, key=lambda c: c.get("onsetDateTime", ""), reverse=True)[:5]:
            add(self.first_chunk(c["id"]))
        # Visits: where it was diagnosed, and the newest visits for it
        enc = [self.res[bare(c["encounter"]["reference"])] for c in instances
               if "encounter" in c and bare(c["encounter"]["reference"]) in self.res]
        enc += [e for e in self.of["Encounter"] if any(coding({"code": rc})["code"] == code for rc in e.get("reasonCode", []))]
        diag_enc = bare(newest["encounter"]["reference"]) if "encounter" in newest else None
        for e in latest(enc, lambda e: e["id"], 3) + ([self.res[diag_enc]] if diag_enc in self.res else []):
            add(self.first_chunk(e["id"]))
        # Medicines, procedures and care plans that name this condition as their reason
        meds = [m for m in self.of["MedicationRequest"] if refs_to(m, "reasonReference") & ids]

        def drug(m):
            if "medicationCodeableConcept" in m:
                return coding(m, "medicationCodeableConcept").get("display")
            return coding(self.res.get(bare(m["medicationReference"]["reference"]), {})).get("display")
        for m in latest(meds, drug, 6):
            add(self.first_chunk(m["id"]))
            if "medicationReference" in m:  # the drug's name is in the Medication record's chunk
                add(self.first_chunk(bare(m["medicationReference"]["reference"])))
        procs = [p for p in self.of["Procedure"] if refs_to(p, "reasonReference") & ids]
        for p in latest(procs, lambda p: coding(p).get("display"), 5):
            add(self.first_chunk(p["id"]))
        admins = [a for a in self.of["MedicationAdministration"] if refs_to(a, "reasonReference") & ids]
        for a in latest(admins, lambda a: a["id"], 2):
            add(self.first_chunk(a["id"]))
        plans = [p for p in self.of["CarePlan"] if refs_to(p, "addresses") & ids]
        for p in latest(plans, lambda p: p["id"], 2):
            add(self.first_chunk(p["id"]))
        # Measurements: those the map lists for this condition that this patient has, priority 1
        # first, at most MAX_MEASURES kinds. Acute: the newest readings taken at the condition's own
        # visits. Chronic: the history chunk (newest SERIES_READINGS shown), or the single readings.
        entry = self.measures.get(code, {})
        visit_ids = {e["id"] for e in enc}
        kinds = 0
        for measure in entry.get("measures", []):
            if kinds == MAX_MEASURES:
                break
            obs = [o for o in self.of["Observation"] if coding(o)["code"] == measure["loinc"]]
            if entry["course"] == "acute":
                obs = [o for o in obs if bare((o.get("encounter") or {}).get("reference", "")) in visit_ids]
                chosen = [self.first_chunk(o["id"]) for o in latest(obs, lambda o: o["id"], ACUTE_READINGS)]
            else:
                series = sorted({cid for o in obs for cid in self.holding.get(o["id"], []) if cid.startswith("series:")})
                chosen = series or [self.first_chunk(o["id"]) for o in latest(obs, lambda o: o["id"], 2)]
            chosen = [c for c in chosen if c]
            for c in chosen:
                add(c)
            kinds += bool(chosen)
        # The clinical note of the visit where it was diagnosed
        if diag_enc:
            notes = [d for d in self.of["DiagnosticReport"]
                     if bare((d.get("encounter") or {}).get("reference", "")) == diag_enc and d.get("presentedForm")]
            for d in notes[:1]:  # the part of the note that holds its assessment and plan
                parts = sorted(c for c in self.holding.get(d["id"], []) if not c.startswith("series:"))
                add(next((c for c in parts if "# Assessment" in self.chunks[c]["text"]), parts[0] if parts else None))
        return [i for i in (self.item(c) for c in picked) if i]

    def seeds(self) -> list[dict]:
        by_code = defaultdict(list)
        for c in self.of["Condition"]:
            if coding(c)["code"] not in NOT_HEALTH:
                by_code[coding(c)["code"]].append(c)
        candidates = []
        for code, instances in by_code.items():
            active = any(coding(c, "clinicalStatus").get("code") == "active" for c in instances)
            records = self.seed_records(instances)
            onset = max(c.get("onsetDateTime", "") for c in instances)
            candidates.append((active, len(records), onset, code, instances, records))
        # Active conditions with the most linked records first, then past conditions, newest first;
        # dental conditions last in each group
        def dental(c):
            return any(w in coding(c[4][0])["display"].lower() for w in DENTAL)
        active = sorted((c for c in candidates if c[0]), key=lambda c: (dental(c), -c[1], c[3]))
        past = sorted((c for c in candidates if not c[0]), key=lambda c: (c[3],))
        past = sorted(past, key=lambda c: (c[2], c[1]), reverse=True)
        past = sorted(past, key=dental)
        out, taken = [], []
        for active_now, _, onset, code, instances, records in active + past:
            linked = {i["chunk_id"] for i in records if not i["cite"] or not i["cite"][0].startswith("Condition/")}
            if any(linked and len(linked & t) / min(len(linked), len(t)) >= OVERLAP for t in taken if t):
                continue
            taken.append(linked)
            first = min(instances, key=lambda c: c.get("onsetDateTime", ""))
            out.append({
                "condition": {"code": code, "name": coding(first)["display"],
                              "status": "active" if active_now else "resolved",
                              "episodes": len(instances), "first_onset": first.get("onsetDateTime", "")[:10],
                              "course": self.measures.get(code, {}).get("course", ""),
                              "latest_onset": onset[:10]},
                "records": records,
                "dental": any(w in coding(first)["display"].lower() for w in DENTAL),
            })
        return out


# Whole-record seeds for one patient, one per type the patient has data for: the complete answer set
# for a question about the record as a whole. A type with no records is left out (no "none" answers).
def record_seeds(patient: "Patient") -> dict[str, dict]:
    def when(r):
        return (patient.chunks.get(patient.first_chunk(r["id"]) or "") or {}).get("date") or ""

    def chunks_of(rows):
        out = []
        for r in sorted(rows, key=when, reverse=True):
            cid = patient.first_chunk(r["id"])
            if cid and cid not in out:
                out.append(cid)
        return out

    of, topics = patient.of, {}
    meds = [m for m in of["MedicationRequest"] if m.get("status") == "active"]
    ids = chunks_of(meds)
    for m in meds:  # a drug named by reference: its name is in the Medication record's chunk
        if "medicationReference" in m:
            ref = patient.first_chunk(bare(m["medicationReference"]["reference"]))
            if ref and ref not in ids:
                ids.append(ref)
    topics["all_medicines"] = ("All current medicines", ids)
    conditions = [c for c in of["Condition"]
                  if coding(c, "clinicalStatus").get("code") == "active" and coding(c)["code"] not in NOT_HEALTH]
    topics["all_conditions"] = ("All active health conditions", chunks_of(conditions))
    er = [e for e in of["Encounter"] if (e.get("class") or {}).get("code") == "EMER"]
    stays = [e for e in of["Encounter"] if (e.get("class") or {}).get("code") == "IMP"]
    topics["visit_count"] = ("Emergency room visits", chunks_of(er)) if er else ("Hospital stays", chunks_of(stays))
    topics["last_visit"] = ("Most recent visit", chunks_of(of["Encounter"])[:1])
    measures = [("29463-7", "Weight over time"), ("85354-9", "Blood pressure over time")]
    if int(hashlib.sha256(patient.patient["id"].encode()).hexdigest(), 16) % 2:
        measures.reverse()
    for loinc, label in measures:
        obs = [o for o in of["Observation"] if coding(o)["code"] == loinc]
        series = sorted({c for o in obs for c in patient.holding.get(o["id"], []) if c.startswith("series:")})
        if series and len(obs) >= 3:
            topics["measurement_trend"] = (label, series)
            break
    out = {}
    for qtype, (label, ids) in topics.items():
        records = [i for i in (patient.item(c) for c in ids) if i]
        if records and len(records) <= RECORD_LIMIT:
            out[qtype] = {"kind": "record", "question_type": qtype, "records": records,
                          "condition": {"code": None, "name": label, "status": "", "episodes": 0,
                                        "first_onset": "", "latest_onset": ""}}
    return out


# The patient's conditions to ask about: the one with the most linked records first, then others
# picked by a hash of the patient ID (non-dental when there are any), so 1,000 patients cover more
# than the few most common chronic conditions
def pick(candidates: list[dict], n: int, patient_id: str) -> list[dict]:
    if len(candidates) <= n:
        return candidates
    chosen, rest = candidates[:1], candidates[1:]
    pool = [c for c in rest if not c["dental"]] or rest
    h = int(hashlib.sha256(patient_id.encode()).hexdigest(), 16)
    while len(chosen) < n and pool:
        chosen.append(pool.pop(h % len(pool)))
        h //= 101
    return chosen


# The question types a seed's records can answer
def fits(seed: dict) -> set[str]:
    recs = seed["records"]
    kinds = {r["cite"][0].split("/")[0] for r in recs if r["cite"] and not r["chunk_id"].startswith("series:")}
    series = [r for r in recs if r["chunk_id"].startswith("series:")]
    out = {"condition_status", "explanation"}
    if series or "Observation" in kinds:
        out.add("latest_value")
    if any(len(r["cite"]) >= 3 for r in series):
        out.add("trend")
    if any(r["cite"] and r["cite"][0].startswith("MedicationRequest/") and "status active" in r["text"] for r in recs):
        out.add("current_medicines")
    if "CarePlan" in kinds:
        out.add("care_plan")
    if "Procedure" in kinds or "Immunization" in kinds:
        out.add("event")
    if "Encounter" in kinds:
        out.add("visit")
    if seed["condition"]["episodes"] > 1 or seed["condition"]["status"] == "resolved":
        out.add("condition_history")
    return out


# Gives each seed (one question per seed) the type furthest below its target share that the seed's
# records can answer, never the same type twice for one patient
def assign_types(rows: list[dict]) -> None:
    share = {t: v / sum(CONDITION_SHARE.values()) for t, v in CONDITION_SHARE.items()}
    counts, used = {t: 0 for t in share}, {}
    for n, row in enumerate(r for r in rows if r["kind"] == "condition"):
        options = fits(row) - used.get(row["patient_id"], set()) or fits(row)
        options = [t for t in share if t in options]  # a fixed order, so ties break the same way every run
        best = max(options, key=lambda t: (share[t] * (n + 1) - counts[t], share[t]))
        row["question_type"] = best
        counts[best] += 1
        used.setdefault(row["patient_id"], set()).add(best)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", help="reads data/raw/<name>/fhir and data/processed/<name>/chunks.jsonl")
    ap.add_argument("--fhir-dir", type=Path, help="instead of the --dataset folder (e.g. Coherent, whose names differ)")
    ap.add_argument("--chunks", type=Path, help="instead of the --dataset chunk file")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--patients", nargs="*")
    ap.add_argument("--patients-file", type=Path, help="patient IDs, one per line (# starts a comment)")
    ap.add_argument("--per-patient", type=int, default=2, help="conditions (seeds) per patient")
    ap.add_argument("--questions-per-seed", type=int, default=1)
    ap.add_argument("--min-age", type=int, default=0)
    ap.add_argument("--map", type=Path, default=MEASURE_MAP, help="condition -> measurements map (CSV)")
    args = ap.parse_args()
    if not args.dataset and not (args.fhir_dir and args.chunks):
        ap.error("give --dataset, or both --fhir-dir and --chunks")
    args.fhir_dir = args.fhir_dir or fhir_dir_of(args.dataset)
    args.chunks = args.chunks or chunks_of(args.dataset)
    for path in (args.fhir_dir, args.chunks):
        if not path.exists():
            ap.error(f"not found: {path}")
    args.out.parent.mkdir(parents=True, exist_ok=True)

    wanted = set(args.patients or [])
    if args.patients_file:
        wanted |= {l.split("#")[0].strip() for l in args.patients_file.read_text().splitlines()} - {""}
    wanted = wanted or None
    measure_map = load_measure_map(args.map)
    # The gap report checks the map against the whole dataset, whichever patients the seeds are for
    stats, seen = visit_stats(args.fhir_dir)
    gaps = map_gaps(stats, measure_map, seen)
    gaps_path = args.out.with_name(args.out.stem + ".map-gaps.json")
    gaps_path.write_text(json.dumps(gaps, indent=1) + "\n", encoding="utf-8")
    print(f"measurement map: {len(measure_map)} conditions; gap report: {len(gaps['unmapped_conditions'])} unmapped "
          f"conditions, {len(gaps['recorded_but_not_mapped'])} measurements recorded at visits but not mapped -> {gaps_path}")
    chunks = load_chunks(args.chunks, wanted)
    if not chunks:
        raise SystemExit(f"no chunks for these patients in {args.chunks}")
    dataset = next(iter(chunks.values()))[0]["dataset"]
    if args.dataset and dataset != args.dataset:
        print(f"note: the chunk file calls its dataset {dataset!r}; seeds are labelled with that name")
    rows, plans, skipped = [], [], defaultdict(int)
    for f in sorted(args.fhir_dir.glob("*.json")):
        bundle = json.loads(f.read_text(encoding="utf-8"))
        resources = [e["resource"] for e in bundle.get("entry", [])]
        pats = [r for r in resources if r["resourceType"] == "Patient"]
        if not pats or (wanted and pats[0]["id"] not in wanted):
            continue
        pid = pats[0]["id"]
        if pid in EV1_PATIENTS:
            skipped["EV-1 patient"] += 1; continue
        if "deceasedDateTime" in pats[0]:
            skipped["deceased"] += 1; continue
        if pid not in chunks:
            skipped["not in chunks"] += 1; continue
        patient = Patient(resources, chunks[pid], measure_map)
        header = patient.header()
        if header["age"] < args.min_age:
            skipped["under min age"] += 1; continue
        seeds = [dict(s, kind="condition") for s in pick(patient.seeds(), args.per_patient, pid)]
        records = record_seeds(patient) if args.questions_per_seed == 1 else {}
        if not seeds and not records:
            skipped["no health conditions"] += 1; continue
        plans.append((pid, header, seeds, records))
    if skipped.get("not in chunks") and not plans:
        raise SystemExit(f"none of the patients in {args.fhir_dir} are in {args.chunks}: "
                         "are the FHIR folder and the chunk file from the same dataset?")
    # About RECORD_TARGET of all questions are record-wide: while the set is below that share (or a
    # patient has too few conditions), a patient's last condition seed gives way to the record-wide
    # type furthest below its own share
    record_share = {t: v / RECORD_TARGET for t, v in RECORD_SHARE.items()}
    total, n_record, record_counts = 0, 0, {t: 0 for t in RECORD_SHARE}
    test = test_patients([pid for pid, *_ in plans])
    for pid, header, seeds, records in plans:
        if records and (len(seeds) < args.per_patient or n_record < RECORD_TARGET * (total + args.per_patient)):
            qtype = max(records, key=lambda t: (record_share[t] * (n_record + 1) - record_counts[t], record_share[t]))
            seeds = seeds[:args.per_patient - 1] + [records[qtype]]
            record_counts[qtype] += 1
            n_record += 1
        for n, seed in enumerate(seeds, start=1):
            seed.pop("dental", None)
            rows.append({"seed_id": f"{pid[:8]}-{n}", "patient_id": pid, "dataset": dataset,
                         "split": "test" if pid in test else "dev", "style": style_of(f"{pid[:8]}-{n}"),
                         **({"reason": reason_of(f"{pid[:8]}-{n}")} if style_of(f"{pid[:8]}-{n}") == "context" else {}),
                         "patient": header,
                         "questions": 1 if seed["kind"] == "record" else args.questions_per_seed, **seed})
        total += len(seeds)
    if args.questions_per_seed == 1:
        assign_types(rows)
    args.out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    chars = [sum(len(i["text"]) for i in r["records"]) for r in rows]
    n_pat = len({r["patient_id"] for r in rows})
    print(f"{n_pat} patients, {len(rows)} seeds, {len(rows) * args.questions_per_seed} questions; skipped {dict(skipped)}")
    if chars:
        chars.sort()
        print(f"record text per seed: median {chars[len(chars)//2]} chars, p95 {chars[int(len(chars)*.95)]}, "
              f"max {chars[-1]}, total {sum(chars)}")
        print("splits:", {s: sum(1 for r in rows if r["split"] == s) for s in ("dev", "test")})
        if args.questions_per_seed == 1:
            n = len(rows)
            print("types (actual / target):", ", ".join(f"{t} {sum(r['question_type'] == t for r in rows)}/{share * n:.0f}"
                                                      for t, share in TYPE_SHARE.items()))


if __name__ == "__main__":
    main()
