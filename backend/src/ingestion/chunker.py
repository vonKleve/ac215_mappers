"""Turn FHIR patient bundles into retrieval chunks.

Reads:  <fhir_dir>/*.json                       (Synthea / Coherent patient bundles)
Writes: data/processed/<dataset>/chunks.jsonl   (one chunk per line, see domains/retrieval/chunks.py)
        data/processed/<dataset>/manifest.json  (what was built, from what, when)

Chunk IDs are FHIR resource IDs, the same IDs the loader puts into HAPI, so every
citation can be looked up in both places. Resource types skipped by the loader are
skipped here too.
"""
import base64
import collections
import datetime as dt
import hashlib
import json
import re
from collections.abc import Collection
from pathlib import Path

from ingestion.fhir_loader import SKIP_TYPES, ordered_files

MAX_NOTE_CHARS = 2000   # longer notes are split into several chunks
MIN_SERIES = 2          # readings needed before a lab/vital gets a history chunk

DATE_FIELDS = ["effectiveDateTime", "issued", "onsetDateTime", "authoredOn",
               "performedDateTime", "occurrenceDateTime", "recordedDate",
               "started", "createdDateTime", "created", "date", "birthDate"]
PERIOD_FIELDS = ["effectivePeriod", "period", "performedPeriod"]


# ---------- small helpers ----------

def cc_text(cc):
    """Readable label for a FHIR CodeableConcept (or a list of them)."""
    if not cc:
        return ""
    if isinstance(cc, list):
        return "; ".join(t for t in (cc_text(c) for c in cc) if t)
    if cc.get("text"):
        return cc["text"]
    codings = cc.get("coding", [])
    for coding in codings:
        if coding.get("display"):
            return coding["display"]
    return codings[0].get("code", "") if codings else ""


def get_date(r):
    for f in DATE_FIELDS:
        if isinstance(r.get(f), str):
            return r[f][:10]
    for f in PERIOD_FIELDS:
        if isinstance(r.get(f), dict) and r[f].get("start"):
            return r[f]["start"][:10]
    return ""


def fmt_num(v):
    if isinstance(v, float):
        return f"{v:.2f}".rstrip("0").rstrip(".")
    return str(v)


def value_text(r):
    if "valueQuantity" in r:
        q = r["valueQuantity"]
        return f"{fmt_num(q.get('value'))} {q.get('unit') or q.get('code') or ''}".strip()
    if "valueCodeableConcept" in r:
        return cc_text(r["valueCodeableConcept"])
    if "valueAttachment" in r:
        return describe_attachment(r["valueAttachment"])
    if "valueSampledData" in r:
        return "waveform data (not shown)"
    for k in ("valueString", "valueInteger", "valueBoolean"):
        if k in r:
            return str(r[k])
    return ""


def decode_text(att):
    """Decode a base64 text attachment (clinical notes). Images etc. return None."""
    if "data" in att and att.get("contentType", "").startswith("text"):
        return base64.b64decode(att["data"]).decode("utf-8", errors="replace").strip()
    return None


def describe_attachment(att):
    """One-line description of a non-text attachment, never its binary payload."""
    if att.get("url"):
        return f"linked file {att['url']} ({att.get('contentType', 'unknown type')})"
    return f"embedded {att.get('contentType', 'binary')} attachment"


def clean_name(r):
    name = (r.get("name") or [{}])[0]
    full = " ".join(name.get("given", []) + [name.get("family", "")])
    return re.sub(r"\d+", "", full).strip()   # Synthea appends digits to names


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


# ---------- one readable line per resource ----------

def render(r):
    t, d = r["resourceType"], get_date(r)
    name = cc_text(r.get("code"))

    if t == "Patient":
        parts = [f"Patient: {clean_name(r)}", f"gender {r.get('gender', 'unknown')}",
                 f"born {r.get('birthDate', 'unknown')}"]
        if r.get("deceasedDateTime"):
            parts.append(f"died {r['deceasedDateTime'][:10]}")
        return ", ".join(parts)

    if t == "Observation":
        kind = cc_text(r.get("category")) or "Observation"
        if r.get("component"):
            vals = "; ".join(f"{cc_text(c.get('code'))}: {value_text(c)}" for c in r["component"])
            return f"{kind} on {d}: {name}. {vals}"
        return f"{kind} on {d}: {name} = {value_text(r)}"

    if t == "Condition":
        s = f"Condition: {name}, status {cc_text(r.get('clinicalStatus')) or 'unknown'}, onset {d or 'unknown'}"
        if r.get("abatementDateTime"):
            s += f", resolved {r['abatementDateTime'][:10]}"
        return s

    if t == "Encounter":
        s = f"Encounter on {d}: {cc_text(r.get('type')) or 'visit'} ({(r.get('class') or {}).get('code', '')})"
        if r.get("reasonCode"):
            s += f", reason: {cc_text(r['reasonCode'])}"
        return s

    if t == "MedicationRequest":
        med = cc_text(r.get("medicationCodeableConcept")) or \
            (r.get("medicationReference") or {}).get("display", "medication")
        s = f"Medication prescribed on {d}: {med}, status {r.get('status', 'unknown')}"
        if r.get("reasonCode"):
            s += f", reason: {cc_text(r['reasonCode'])}"
        return s

    if t == "Procedure":
        s = f"Procedure on {d}: {name}"
        if r.get("reasonCode"):
            s += f", reason: {cc_text(r['reasonCode'])}"
        return s

    if t == "Immunization":
        return f"Immunization on {d}: {cc_text(r.get('vaccineCode'))}"

    if t == "AllergyIntolerance":
        s = f"Allergy: {name}, recorded {d or 'unknown'}"
        if r.get("criticality"):
            s += f", criticality {r['criticality']}"
        reactions = [cc_text(m) for rx in r.get("reaction", []) for m in rx.get("manifestation", [])]
        if reactions:
            s += f", reactions: {', '.join(reactions)}"
        return s

    if t == "CarePlan":
        acts = [cc_text((a.get("detail") or {}).get("code")) for a in r.get("activity", [])]
        s = f"Care plan from {d}: {cc_text(r.get('category')) or 'care plan'}, status {r.get('status', 'unknown')}"
        if any(acts):
            s += f". Activities: {'; '.join(a for a in acts if a)}"
        return s

    if t == "ImagingStudy":
        series = [f"{(sr.get('modality') or {}).get('code', '')} of "
                  f"{(sr.get('bodySite') or {}).get('display', 'unspecified site')}"
                  for sr in r.get("series", [])]
        return (f"Imaging study on {d}: {cc_text(r.get('procedureCode')) or 'imaging'}"
                + (f" ({'; '.join(series)})" if series else ""))

    if t == "Media":
        content = r.get("content") or {}
        return (f"Media on {d}: {cc_text(r.get('modality')) or cc_text(r.get('type')) or 'image'}, "
                f"{describe_attachment(content)}")

    # Generic fallback: type + best available label + date
    label = name or cc_text(r.get("type")) or cc_text(r.get("category"))
    return f"{t}{' on ' + d if d else ''}{': ' + label if label else ''}"


# ---------- per-bundle processing ----------

def note_chunks(r, pid, seen_notes):
    """Decoded clinical notes from DocumentReference / DiagnosticReport, split if long."""
    atts = [c.get("attachment", {}) for c in r.get("content", [])] + r.get("presentedForm", [])
    texts = [t for t in (decode_text(a) for a in atts) if t]
    links = [describe_attachment(a) for a in atts if not decode_text(a)]
    out, d = [], get_date(r)
    kind = cc_text(r.get("type")) or cc_text(r.get("code")) or "clinical note"

    for text in texts:
        h = hashlib.sha1(text.encode()).hexdigest()
        if h in seen_notes:     # Synthea stores the same note in two resources; keep one
            continue
        seen_notes.add(h)
        pieces = split_note(text)
        for i, piece in enumerate(pieces):
            cid = r["id"] if len(pieces) == 1 else f"{r['id']}#{i}"
            out.append(chunk(cid, pid, r["resourceType"], d,
                             f"Clinical note ({kind}) dated {d}:\n{piece}", [r["id"]]))
    if links:
        cid = r["id"] if not texts else f"{r['id']}#file"
        out.append(chunk(cid, pid, r["resourceType"], d,
                         f"{r['resourceType']} on {d}: {kind}, {'; '.join(links)}", [r["id"]]))
    return out


def split_note(text):
    if len(text) <= MAX_NOTE_CHARS:
        return [text]
    pieces, current = [], ""
    paras = []
    for para in re.split(r"\n\s*\n", text):
        paras += [para[i:i + MAX_NOTE_CHARS] for i in range(0, len(para), MAX_NOTE_CHARS)]
    for para in paras:
        if current and len(current) + len(para) > MAX_NOTE_CHARS:
            pieces.append(current.strip())
            current = ""
        current += para + "\n\n"
    if current.strip():
        pieces.append(current.strip())
    return pieces


def chunk(cid, pid, rtype, date, text, source_ids):
    return {"id": cid, "patient_id": pid, "resource_type": rtype, "date": date or None,
            "text": text, "source_ids": source_ids}


def process_bundle(path):
    """Chunks for one patient bundle, or None for bundles without a Patient (shared bundles)."""
    bundle = json.loads(path.read_text(encoding="utf-8"))
    return process_resources([e["resource"] for e in bundle.get("entry", []) if "resource" in e])


def process_resources(resources):
    """Chunks for one patient's resources (a bundle's, or HAPI's Patient/<id>/$everything), or
    None when there is no Patient among them."""
    patients = [r for r in resources if r["resourceType"] == "Patient"]
    if not patients:
        return None     # shared hospital / practitioner bundles
    pid = patients[0]["id"]

    chunks, seen_notes = [], set()
    series = collections.defaultdict(list)   # lab/vital name -> [(date, value, unit, obs id)]

    for r in resources:
        t = r["resourceType"]
        if t in SKIP_TYPES:
            continue
        if t in ("DocumentReference", "DiagnosticReport") and (
                r.get("content") or r.get("presentedForm")):
            notes = note_chunks(r, pid, seen_notes)
            chunks += notes
            if notes or t == "DocumentReference":
                continue   # DocumentReference with an already-seen note: nothing new to add
        if t == "Observation":
            d = get_date(r)
            for part in [r] + r.get("component", []):
                q = part.get("valueQuantity")
                if q and isinstance(q.get("value"), (int, float)):
                    series[cc_text(part.get("code"))].append(
                        (d, q["value"], q.get("unit", ""), r["id"]))
        chunks.append(chunk(r["id"], pid, t, get_date(r), render(r), [r["id"]]))

    # One "history" chunk per lab/vital, so trend questions see the full series
    for label, rows in series.items():
        if len(rows) < MIN_SERIES or not label:
            continue
        rows.sort()
        unit = rows[0][2]
        lines = [f"{d}: {fmt_num(v)} {u} [Observation/{oid}]" for d, v, u, oid in rows]
        text = (f"History of {label} ({unit}) for this patient: {len(rows)} readings "
                f"from {rows[0][0]} to {rows[-1][0]}.\n" + "\n".join(lines))
        chunks.append(chunk(f"series:{pid}:{slug(label)}", pid, "ObservationSeries",
                            rows[-1][0], text, [oid for *_, oid in rows]))
    return chunks


def build_chunks(fhir_dir: Path, out_dir: Path, dataset: str, limit: int | None = None,
                 exclude: set[str] = frozenset(),
                 patients: Collection[str] | None = None) -> Path:
    """exclude: bundle file names to leave out (e.g. ones that failed to load into HAPI).
    patients: only these patients' bundles, chosen exactly as the loader chooses them."""
    _, files = ordered_files(fhir_dir, patients)   # patient bundles only, same order as the loader
    if limit:
        files = files[:limit]
    if exclude:
        print(f"leaving out {len(exclude)} bundle(s) that are not in HAPI: {', '.join(sorted(exclude))}")
        files = [f for f in files if f.name not in exclude]
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "chunks.jsonl"
    counts, seen_ids, n_patients = collections.Counter(), collections.Counter(), 0

    with out_path.open("w", encoding="utf-8") as f:
        for path in files:
            chunks = process_bundle(path)
            if chunks is None:
                print(f"skipped (no Patient resource): {path.name}")
                continue
            n_patients += 1
            for c in chunks:
                if c["id"] in seen_ids:      # should not happen; IDs must be unique
                    c["id"] = f"{c['id']}#dup{seen_ids[c['id']]}"
                    print(f"  warning: duplicate chunk id, renamed to {c['id']}")
                seen_ids[c["id"]] += 1
                c["dataset"] = dataset
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
                counts[c["resource_type"]] += 1
            print(f"[{n_patients}/{len(files)}] {path.name}: {len(chunks)} chunks")

    manifest = {"dataset": dataset, "source_dir": fhir_dir.as_posix(), "patients": n_patients,
                "chunks": sum(counts.values()), "by_type": dict(counts.most_common()),
                "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print(f"\n{n_patients} patients, {sum(counts.values())} chunks -> {out_path}")
    for rtype, n in counts.most_common():
        print(f"  {rtype:28s}{n}")
    return out_path
