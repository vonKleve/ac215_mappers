"""Probe MedlinePlus Connect with every code in our datasets, once, and report the hit rate.

Step 1 of the MedlinePlus tool. Collects the condition (SNOMED CT; Synthea v4 codes dental and oral
conditions in ICD-10-CM), observation (LOINC: labs, lab panels, vital signs, surveys) and medicine
(RxNorm) codes in
data/raw/<dataset>/fhir, sends each code to MedlinePlus Connect once, code only (no display name, so
Connect can't fall back to a name match for drugs), saves every raw response and writes a report.
Standard library only. The VM can't reach MedlinePlus, so run it in Git Bash from the repo root:

    export PATH="$HOME/.local/bin:$PATH" PYTHONUTF8=1
    uv run --no-project --python 3.14 medlineplus/connect_probe.py --limit 5   # smoke test
    uv run --no-project --python 3.14 medlineplus/connect_probe.py             # all the rest

Connect serves at most 100 requests a minute per IP, and an IP over that limit is not served again
for 300 seconds. This sends at most 80 a minute (--per-minute) and stops at the first HTTP error or
unexpected response. Rerunning the same command resumes: codes already answered are skipped.

Output, in data/medlineplus/connect-<date of the first run>/ (gitignored, like all of data/):
  codes.json       every code: system, names, kinds, patients per dataset
  responses.jsonl  one line per code: request URL, time, HTTP status, raw Atom XML
  errors.jsonl     requests that failed (not counted as answered)
  results.csv      one row per code and kind: hit, number of pages, page titles and URLs
  report.md        hit rate per code type, which kinds of page, the most common misses
"""

import argparse
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RAW = REPO / "data" / "raw"
OUT = REPO / "data" / "medlineplus"
CONNECT = "https://connect.medlineplus.gov/service"
USER_AGENT = "MAP-medlineplus-probe/1.0 (Harvard AC215 student project; one request per code)"
ATOM = "{http://www.w3.org/2005/Atom}"
MAX_PER_MINUTE = 90  # Connect's limit is 100; keep a margin

SNOMED, LOINC = "http://snomed.info/sct", "http://loinc.org"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
ICD10 = "http://hl7.org/fhir/sid/icd-10"  # Synthea's label for its ICD-10-CM codes (dental, oral, Z00.00)
# FHIR code system -> (name in the report, Connect's OID for it)
SYSTEMS = {
    SNOMED: ("SNOMED CT", "2.16.840.1.113883.6.96"),
    LOINC: ("LOINC", "2.16.840.1.113883.6.1"),
    RXNORM: ("RxNorm", "2.16.840.1.113883.6.88"),
    ICD10: ("ICD-10-CM", "2.16.840.1.113883.6.90"),
}

# Conditions that record social history, admin or a visit, not a health problem, so a Connect miss
# is right. The union of the evaluation's three lists (build_ev1.py SOCIAL_HISTORY,
# build_questions.py NOT_HEALTH_CONDITIONS, synth/build_seeds.py NOT_HEALTH), minus what they leave
# out for other reasons: drug misuse/abuse (sensitive) and pregnancy/tubal ligation history (past).
NOT_HEALTH = {
    # ICD-10-CM: visits and admin
    "Z00.00", "Z01.20", "Z01.21", "Z01.818", "Z13.0", "Z13.6", "Z13.89", "Z40.09", "Z40.8", "Z41.8",
    "R69",  # Illness, unspecified
    # SNOMED CT
    "224299000",  # Received higher education
    "473461003",  # Educated to high school level
    "224295006",  # Only received primary school education
    "160903007",  # Full-time employment
    "160904001",  # Part-time employment
    "73438004",  # Unemployed
    "741062008",  # Not in labor force
    "1187604002",  # Serving in military service
    "73595000",  # Stress
    "422650009",  # Social isolation
    "423315002",  # Limited social contact
    "266934004",  # Transport problem
    "713458007",  # Lack of access to transportation
    "105531004",  # Housing unsatisfactory
    "32911000",  # Homeless
    "160968000",  # Risk activity involvement
    "424393004",  # Reports of violence in the environment
    "706893006",  # Victim of intimate partner abuse
    "266948004",  # Has a criminal record
    "446654005",  # Refugee
    "314529007",  # Medication review due (an admin reminder)
    "160701002",  # Social migrant
    "876882001",  # Died in hospice
}

# Code types, in the order they are asked and reported
KINDS = {
    "condition": "Conditions, health (SNOMED CT)",
    "lab": "Labs (Observation, laboratory)",
    "lab-panel": "Lab panels (DiagnosticReport)",
    "medicine": "Medicines (RxNorm)",
    "condition-icd10": "Conditions, health (ICD-10-CM: dental, oral)",
    "condition-not-health": "Conditions, not health (social, admin, visit)",
    "vital-signs": "Vital signs (Observation)",
    "survey": "Surveys and scores (Observation)",
}
KIND_ORDER = list(KINDS)


def kind_label(kind: str) -> str:
    return KINDS.get(kind, f"Other observations: {kind.removeprefix('observation:')}")


def kind_rank(kind: str) -> int:
    return KIND_ORDER.index(kind) if kind in KINDS else len(KIND_ORDER)


# --- Collect the codes -----------------------------------------------------------------------------

def category_codes(resource: dict) -> set[str]:
    return {c.get("code") for cat in resource.get("category", []) for c in cat.get("coding", [])}


def coded(resource: dict):
    """(kind, CodeableConcept, allowed systems) for each code in a resource that the probe asks about."""
    rtype = resource.get("resourceType")
    if rtype == "Condition":
        yield "condition", resource.get("code"), {SNOMED, ICD10}
    elif rtype == "Observation":
        cats = category_codes(resource) - {None}
        cat = "laboratory" if "laboratory" in cats else min(cats, default="uncategorized")
        kind = {"laboratory": "lab", "vital-signs": "vital-signs", "survey": "survey"}.get(cat, f"observation:{cat}")
        yield kind, resource.get("code"), {LOINC}
    elif rtype == "DiagnosticReport" and "LAB" in category_codes(resource):
        yield "lab-panel", resource.get("code"), {LOINC}
    elif rtype in ("MedicationRequest", "MedicationAdministration", "MedicationStatement"):
        yield "medicine", resource.get("medicationCodeableConcept"), {RXNORM}
    elif rtype == "Medication":  # what a medicationReference points to
        yield "medicine", resource.get("code"), {RXNORM}


def refine(kind: str, system: str, code: str) -> str:
    if kind != "condition":
        return kind
    if code in NOT_HEALTH:
        return "condition-not-health"
    return "condition-icd10" if system == ICD10 else "condition"


def collect(datasets: list[str]) -> list[dict]:
    found: dict[tuple[str, str], dict] = {}
    for dataset in datasets:
        files = sorted((RAW / dataset / "fhir").glob("*.json"))
        print(f"{dataset}: reading {len(files)} files", flush=True)
        started = time.monotonic()
        for n, path in enumerate(files, 1):
            bundle = json.loads(path.read_bytes())
            resources = [entry.get("resource", {}) for entry in bundle.get("entry", [])]
            patient = next((r.get("id") for r in resources if r.get("resourceType") == "Patient"), None)
            if patient is None:  # shared bundles (hospitals, practitioners) hold no clinical codes
                continue
            for resource in resources:
                for kind, concept, allowed in coded(resource):
                    for coding in (concept or {}).get("coding", []):
                        system, code = coding.get("system"), coding.get("code")
                        if system not in allowed or not code:
                            continue
                        item = found.setdefault((system, code), {
                            "system": system, "code": code, "names": Counter(), "kinds": set(),
                            "patients": set(), "records": 0, "by_dataset": defaultdict(set)})
                        item["names"][coding.get("display", "")] += 1
                        item["kinds"].add(refine(kind, system, code))
                        item["patients"].add(patient)
                        item["by_dataset"][dataset].add(patient)
                        item["records"] += 1
            if n % 200 == 0:
                print(f"  {n}/{len(files)} files, {time.monotonic() - started:.0f} s", flush=True)
    codes = []
    for item in found.values():
        name, oid = SYSTEMS[item["system"]]
        names = [n for n, _ in item["names"].most_common() if n]
        codes.append({
            "system": name, "fhir_system": item["system"], "oid": oid, "code": item["code"],
            "name": names[0] if names else "", "other_names": names[1:4],
            "kinds": sorted(item["kinds"], key=kind_rank), "patients": len(item["patients"]),
            "records": item["records"],
            "by_dataset": {d: len(p) for d, p in sorted(item["by_dataset"].items())}})
    codes.sort(key=lambda c: (kind_rank(c["kinds"][0]), -c["patients"], c["system"], c["code"]))
    return codes


# --- Ask Connect -----------------------------------------------------------------------------------

class Stop(Exception):
    """Stop the run: Connect answered with an error or something that isn't an Atom feed."""


def request_url(item: dict) -> str:
    return CONNECT + "?" + urllib.parse.urlencode({
        "mainSearchCriteria.v.cs": item["oid"],
        "mainSearchCriteria.v.c": item["code"],
        "informationRecipient.languageCode.c": "en",
        "knowledgeResponseType": "text/xml",  # an Atom feed (the documented default)
    })


def ask(item: dict, timeout: float) -> dict:
    url = request_url(item)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status, ctype = response.status, response.headers.get("Content-Type", "")
                body = response.read().decode("utf-8", errors="replace")
            break
        except urllib.error.HTTPError as err:  # an answer from the server: maybe the rate limit, so stop
            text = err.read(2000).decode("utf-8", errors="replace")
            raise Stop(f"HTTP {err.code} {err.reason} for {url}\n{text}") from err
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:  # no answer: retry once
            if attempt == 2:
                raise Stop(f"No answer twice for {url}: {err}") from err
            print(f"  no answer ({err}); retrying in 30 s", flush=True)
            time.sleep(30)
    try:
        root = ET.fromstring(body)
    except ET.ParseError as err:
        raise Stop(f"Not XML (HTTP {status}, {ctype}) for {url}\n{body[:2000]}") from err
    if root.tag != ATOM + "feed":
        raise Stop(f"Not an Atom feed ({root.tag}) for {url}\n{body[:2000]}")
    return {"system": item["system"], "oid": item["oid"], "code": item["code"], "url": url,
            "fetched": datetime.now(UTC).isoformat(timespec="seconds"), "status": status,
            "content_type": ctype, "body": body}


def answered(path: Path) -> dict[tuple[str, str], dict]:
    if not path.exists():
        return {}
    records = []
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:  # a line cut off by Ctrl+C: that code is asked again
                continue
    return {(r["oid"], r["code"]): r for r in records}


def run(codes: list[dict], out: Path, per_minute: float, limit: int | None, timeout: float) -> None:
    done = answered(out / "responses.jsonl")
    todo = [c for c in codes if (c["oid"], c["code"]) not in done]
    if limit is not None:
        todo = todo[:limit]
    minutes = len(todo) / per_minute
    print(f"{len(codes)} codes: {len(done)} answered before, asking {len(todo)} now "
          f"(about {minutes:.0f} min at {per_minute:.0f} a minute)", flush=True)
    interval, next_start = 60.0 / per_minute, 0.0
    with (out / "responses.jsonl").open("a", encoding="utf-8") as responses:
        for n, item in enumerate(todo, 1):
            time.sleep(max(0.0, next_start - time.monotonic()))
            next_start = time.monotonic() + interval  # start to start, so never more than per_minute
            try:
                record = ask(item, timeout)
            except Stop as err:
                with (out / "errors.jsonl").open("a", encoding="utf-8") as errors:
                    errors.write(json.dumps({"code": item["code"], "system": item["system"],
                                             "time": datetime.now(UTC).isoformat(timespec="seconds"),
                                             "error": str(err)}) + "\n")
                print(f"\nStopped at {item['system']} {item['code']} after {n - 1} new answers:\n{err}\n"
                      "If Connect stopped serving this IP, wait at least 5 minutes, then rerun the same "
                      "command: it resumes.", file=sys.stderr)
                raise SystemExit(1) from err
            responses.write(json.dumps(record) + "\n")
            responses.flush()
            if n % 50 == 0 or n == len(todo):
                print(f"  {n}/{len(todo)} asked", flush=True)


# --- Report ----------------------------------------------------------------------------------------

def pages(body: str) -> list[dict]:
    root = ET.fromstring(body)
    found = []
    for entry in root.findall(ATOM + "entry"):
        link = next((a.get("href") for a in entry.findall(ATOM + "link") if a.get("href")), "")
        summary = entry.findtext(ATOM + "summary") or ""
        found.append({"title": (entry.findtext(ATOM + "title") or "").strip(), "url": link,
                      "kind": page_kind(link), "summary_chars": len(summary)})
    return found


def page_kind(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    path = parts.path
    if parts.netloc.endswith("medlineplus.gov"):
        if path.startswith("/lab-tests/"):
            return "lab test"
        if path.startswith("/druginfo/meds/"):
            return "drug"
        if path.startswith("/druginfo/natural/"):
            return "herb/supplement"
        if path.startswith("/genetics/"):
            return "genetics"
        if path.startswith("/ency/"):
            return "encyclopedia"
        if re.fullmatch(r"/[a-z0-9-]+\.html", path):
            return "health topic"
    return f"other ({parts.netloc}{path.rsplit('/', 1)[0]}/)"


def pct(part: float, whole: float) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "-"


def table(header: list[str], rows: list[list]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c).replace("|", "/") for c in row) + " |" for row in rows]
    return lines + [""]


def semantic_tag(name: str) -> str:
    match = re.search(r"\(([^()]+)\)\s*$", name)
    return match.group(1) if match else "no tag"


def report(codes: list[dict], out: Path, run_date: str) -> None:
    done = answered(out / "responses.jsonl")
    rows = []  # one per code and kind
    for item in codes:
        record = done.get((item["oid"], item["code"]))
        found = pages(record["body"]) if record else None
        for kind in item["kinds"]:
            rows.append({"kind": kind, "item": item, "asked": record is not None, "pages": found or []})
    with (out / "results.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["kind", "system", "code", "name", "patients", "records", "asked", "hit",
                         "pages", "page_kinds", "titles", "urls"])
        for r in rows:
            item, found = r["item"], r["pages"]
            writer.writerow([r["kind"], item["system"], item["code"], item["name"], item["patients"],
                             item["records"], r["asked"], bool(found), len(found),
                             " | ".join(p["kind"] for p in found), " | ".join(p["title"] for p in found),
                             " ".join(p["url"] for p in found)])

    by_kind: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_kind[r["kind"]].append(r)
    kinds = sorted(by_kind, key=lambda k: (kind_rank(k), k))
    datasets = sorted({d for c in codes for d in c["by_dataset"]})
    fetched = sorted(r["fetched"] for r in done.values())
    lines = [f"# MedlinePlus Connect probe ({run_date})", "",
             f"Datasets: {', '.join(datasets)}. Codes: {len(codes)}; answered: {len(done)}"
             + (f" ({fetched[0]} to {fetched[-1]} UTC)" if fetched else "") + ". "
             "One request per code, code only (no display name). A hit = Connect returned at least "
             "one page. Weighted = share of the code's patients (each patient counted once per code).",
             ""]
    summary = []
    for kind in kinds:
        asked = [r for r in by_kind[kind] if r["asked"]]
        hits = [r for r in asked if r["pages"]]
        patients = sum(r["item"]["patients"] for r in asked)
        hit_patients = sum(r["item"]["patients"] for r in hits)
        summary.append([kind_label(kind), len(by_kind[kind]), len(asked), len(hits),
                        pct(len(hits), len(asked)), pct(hit_patients, patients)])
    lines += ["## Hit rate per code type", ""]
    lines += table(["Code type", "Codes", "Asked", "With a page", "Hit rate", "Weighted"], summary)

    page_kinds = sorted({p["kind"] for r in rows for p in r["pages"]})
    lines += ["## Which pages Connect returns (pages, not codes)", ""]
    lines += table(["Code type", *page_kinds, "Codes with 2+ pages"],
                   [[kind_label(k), *[sum(p["kind"] == pk for r in by_kind[k] for p in r["pages"])
                                      for pk in page_kinds],
                     sum(len(r["pages"]) > 1 for r in by_kind[k])] for k in kinds])

    tags = defaultdict(lambda: [0, 0])
    for r in by_kind.get("condition", []):
        if r["asked"]:
            tags[semantic_tag(r["item"]["name"])][0] += 1
            tags[semantic_tag(r["item"]["name"])][1] += bool(r["pages"])
    lines += ["## Health conditions by SNOMED CT semantic tag", ""]
    lines += table(["Tag", "Codes", "With a page", "Hit rate"],
                   [[t, n, h, pct(h, n)] for t, (n, h) in sorted(tags.items(), key=lambda kv: -kv[1][0])])

    lines += ["## Most common misses (top 25 per code type, by patients)", ""]
    for kind in kinds:
        misses = [r for r in by_kind[kind] if r["asked"] and not r["pages"]]
        if not misses or kind == "condition-not-health":
            continue
        misses.sort(key=lambda r: -r["item"]["patients"])
        lines += [f"### {kind_label(kind)}: {len(misses)} misses", ""]
        lines += table(["Code", "Name", "Patients", "Records"],
                       [[r["item"]["code"], r["item"]["name"], r["item"]["patients"], r["item"]["records"]]
                        for r in misses[:25]])

    lines += ["## Conditions, not health: every code", ""]
    lines += table(["Code", "Name", "Patients", "Pages"],
                   [[r["item"]["code"], r["item"]["name"], r["item"]["patients"],
                     "; ".join(p["title"] for p in r["pages"]) or ("miss" if r["asked"] else "not asked")]
                    for r in sorted(by_kind.get("condition-not-health", []), key=lambda r: -r["item"]["patients"])])

    lines += ["## Sample hits (top 12 per code type, by patients): does the page fit the code?", ""]
    for kind in kinds:
        hits = sorted((r for r in by_kind[kind] if r["pages"]), key=lambda r: -r["item"]["patients"])
        if not hits:
            continue
        lines += [f"### {kind_label(kind)}", ""]
        lines += table(["Code", "Name", "Patients", "Pages (title: URL)"],
                       [[r["item"]["code"], r["item"]["name"], r["item"]["patients"],
                         "; ".join(f"{p['title']}: {p['url']}" for p in r["pages"])] for r in hits[:12]])

    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(["", *table(["Code type", "Codes", "Asked", "With a page", "Hit rate", "Weighted"],
                                summary)]))
    print(f"Report: {out / 'report.md'}\nOne row per code: {out / 'results.csv'}")


# --- Main ------------------------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--datasets", nargs="+", help="folders under data/raw (default: every one with fhir/)")
    parser.add_argument("--out", type=Path, help="output folder (default data/medlineplus/connect-<today>; "
                        "if one connect-* folder exists already, that one, to resume)")
    parser.add_argument("--per-minute", type=float, default=80, help="requests a minute (default 80, at most 90)")
    parser.add_argument("--limit", type=int, help="ask at most this many codes in this run")
    parser.add_argument("--timeout", type=float, default=30, help="seconds to wait for each answer")
    parser.add_argument("--collect-only", action="store_true", help="list the codes; no requests")
    parser.add_argument("--report-only", action="store_true", help="rewrite the report from saved answers")
    parser.add_argument("--recollect", action="store_true", help="read the FHIR files again even if codes.json exists")
    args = parser.parse_args()
    if not 0 < args.per_minute <= MAX_PER_MINUTE:
        parser.error(f"--per-minute must be between 1 and {MAX_PER_MINUTE} (Connect's limit is 100)")

    out = args.out
    if out is None:
        existing = sorted(OUT.glob("connect-*/codes.json"))
        out = existing[-1].parent if len(existing) == 1 else OUT / f"connect-{date.today().isoformat()}"
    out.mkdir(parents=True, exist_ok=True)
    run_date = out.name.removeprefix("connect-")
    print(f"Output: {out}")

    codes_file = out / "codes.json"
    if codes_file.exists() and not args.recollect:
        codes = json.loads(codes_file.read_text(encoding="utf-8"))
        print(f"{len(codes)} codes from {codes_file}")
    else:
        datasets = args.datasets or sorted(p.parent.name for p in RAW.glob("*/fhir") if p.is_dir())
        codes = collect(datasets)
        codes_file.write_text(json.dumps(codes, indent=1), encoding="utf-8")
        counts = Counter(k for c in codes for k in c["kinds"])
        for kind in sorted(counts, key=lambda k: (kind_rank(k), k)):
            print(f"  {kind_label(kind)}: {counts[kind]}")
        print(f"{len(codes)} distinct codes -> {codes_file}")
    if args.collect_only:
        return
    if not args.report_only:
        run(codes, out, args.per_minute, args.limit, args.timeout)
    report(codes, out, run_date)


if __name__ == "__main__":
    main()
