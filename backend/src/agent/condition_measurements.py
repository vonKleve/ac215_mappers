"""Condition measurements: the tests usually used to track a condition, and this patient's
readings of them.

The lookup, condition_measurements.csv (next to this file), links a condition, by the SNOMED code
Synthea writes, to the measurements (LOINC codes: labs, vital signs, scores) usually used to
monitor it, diagnose it or check the safety of its treatment. It is a copy of the evaluation's
evaluation/datasets/synth/measurement-map.csv (PR #29): written by an LLM (Claude) from clinical
knowledge for the conditions in our Synthea datasets, gap-filled against those datasets. Only the
type 2 diabetes rows have a published source (CMS122, CMS951); every other row is unvalidated
("llm"). The evaluation keeps its own copy, which chose the tests of the synthetic question set's
measurement questions: read "Measurement map" in evaluation/datasets/synth/REFERENCE.md before
changing either file.

Which readings a condition gets (as the synthetic question set's seeds pick them):
- chronic: the newest readings in the whole record;
- acute: only readings taken at that condition's own visits (where it was diagnosed, and visits
  whose reason is the condition), so an old flu doesn't pull in years of temperatures.

The codes are Synthea's, as in our FHIR data; other records would need their codes mapped first.
"""
import asyncio
import csv
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import httpx
from opentelemetry import trace
from opentelemetry.trace import SpanKind, StatusCode

from domains.observability import ErrorClass
from ingestion.chunker import cc_text, get_date, value_text

LOOKUP_FILE = Path(__file__).with_name("condition_measurements.csv")
LOINC = "http://loinc.org"
SNOMED = "http://snomed.info/sct"

CONDITIONS_PAGE = 200     # the patient's Conditions read in one search (HAPI's usual page limit)
MAX_MATCHES = 3           # more matching conditions than this: ask the model to pick one
CHRONIC_READINGS = 12     # newest readings per measurement, from the whole record
ACUTE_READINGS = 6        # newest readings per measurement, from the condition's own visits
ACUTE_VISITS = 20         # newest visits whose reason is the condition
CONCURRENT_SEARCHES = 8   # HAPI searches in flight at once
TIMEOUT_S = 15.0

ROLE_TEXT = {"monitor": "tracks the condition", "diagnose": "helps diagnose it",
             "safety": "safety check for its treatment"}
PRIORITY_TEXT = {1: "main", 2: "secondary"}

_tracer = trace.get_tracer("map.agent")


@dataclass(frozen=True)
class Measurement:
    loinc: str
    name: str
    role: str        # monitor | diagnose | safety
    priority: int    # 1 = main, 2 = secondary
    source: str      # "llm", or the published measure behind the row (e.g. CMS122)


@dataclass(frozen=True)
class LookupEntry:
    code: str
    name: str
    course: str                            # acute | chronic
    measurements: tuple[Measurement, ...]  # main first; empty for e.g. dental conditions


def load_lookup(path: Path = LOOKUP_FILE) -> dict[str, LookupEntry]:
    """condition code -> its entry. A row with no LOINC is a condition with no tests listed."""
    rows: dict[str, list[dict]] = {}
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            rows.setdefault(row["condition_code"], []).append(row)
    lookup = {}
    for code, group in rows.items():
        measurements = sorted(
            (Measurement(r["loinc"], r["measurement"], r["role"], int(r["priority"]), r["source"])
             for r in group if r["loinc"]),
            key=lambda m: m.priority)   # stable: the file's order within a priority
        lookup[code] = LookupEntry(code, group[0]["condition"], group[0]["course"], tuple(measurements))
    return lookup


@cache
def lookup() -> dict[str, LookupEntry]:
    return load_lookup()


# ---------- matching the model's words to the patient's conditions ----------

_SEMANTIC_TAG = re.compile(r"\s*\((disorder|finding|situation|procedure|morphologic abnormality)\)\s*$",
                           re.IGNORECASE)
_WORD = re.compile(r"[a-z0-9]+")
_FILLER = frozenset({"a", "an", "and", "for", "has", "have", "i", "my", "of", "the", "with"})


def _stem(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _words(text: str) -> list[str]:
    return [_stem(w) for w in _WORD.findall(_SEMANTIC_TAG.sub("", text).lower()) if w not in _FILLER]


def matches(query: str, code: str, name: str) -> bool:
    """The model's condition matches a record's condition: the same code, or every word the model
    wrote starts a word of the condition's name ("diabetes" matches "Diabetes mellitus type 2")."""
    query = query.strip()
    if query == code:
        return True
    wanted, have = _words(query), _words(name)
    return bool(wanted) and all(any(h.startswith(w) for h in have) for w in wanted)


# ---------- HAPI ----------

class HapiError(Exception):
    """HAPI couldn't answer one of the lookup's searches. The message is safe to give the model."""

    def __init__(self, error_class: ErrorClass, message: str) -> None:
        super().__init__(message)
        self.error_class = error_class


@dataclass
class Hapi:
    """The few searches the lookup makes, always for one patient."""
    client: httpx.AsyncClient
    base_url: str
    patient_id: str
    gate: asyncio.Semaphore

    async def search(self, resource_type: str, params: list[tuple[str, str]]) -> tuple[list[dict], bool]:
        """The resources of one page of a search for this patient, and whether more pages exist."""
        url = f"{self.base_url.rstrip('/')}/{resource_type}"
        # The span records the resource type and status only: the URL holds the patient ID
        async with self.gate:
            with _tracer.start_as_current_span("HAPI request", kind=SpanKind.CLIENT, record_exception=False,
                                               set_status_on_exception=False) as span:
                span.set_attribute("http.request.method", "GET")
                span.set_attribute("fhir.resource_type", resource_type)
                try:
                    # no-cache: HAPI would otherwise reuse a search result for a minute, without new uploads
                    response = await self.client.get(
                        url, params=[("patient", self.patient_id), *params],
                        headers={"Accept": "application/fhir+json", "Cache-Control": "no-cache"},
                        timeout=TIMEOUT_S)
                except httpx.HTTPError as error:
                    span.set_status(StatusCode.ERROR, type(error).__name__)
                    raise HapiError(ErrorClass.HAPI_UNAVAILABLE, "Could not reach the FHIR server.") from error
                span.set_attribute("http.response.status_code", response.status_code)
                if response.status_code != 200:
                    span.set_status(StatusCode.ERROR, f"HTTP {response.status_code}")
                    error_class = (ErrorClass.HAPI_REJECTED if response.status_code < 500
                                   else ErrorClass.HAPI_UNAVAILABLE)
                    raise HapiError(error_class, f"FHIR server error {response.status_code} for {resource_type}.")
        try:
            bundle = response.json()
        except ValueError as error:
            raise HapiError(ErrorClass.HAPI_UNAVAILABLE, "The FHIR server sent an unreadable answer.") from error
        resources = [e["resource"] for e in bundle.get("entry", []) if "resource" in e]
        more = any(link.get("relation") == "next" for link in bundle.get("link", []))
        return resources, more


def _code(resource: dict) -> str:
    """A Condition's code: the first one the lookup knows, else the first one."""
    codes = [c.get("code", "") for c in (resource.get("code") or {}).get("coding", [])]
    return next((c for c in codes if c in lookup()), codes[0] if codes else "")


def _system(resource: dict, code: str) -> str:
    """The code system of a Condition's code (SNOMED CT for Synthea's conditions)."""
    codings = (resource.get("code") or {}).get("coding", [])
    return next((c.get("system", "") for c in codings if c.get("code") == code), SNOMED)


def _reference_id(reference: str) -> str:
    return reference.rsplit("/", 1)[-1]


@dataclass
class Readings:
    measurement: Measurement
    observations: list[dict]
    more: bool


async def _readings(hapi: Hapi, entry: LookupEntry, visits: list[str]) -> list[Readings]:
    """This patient's newest readings of each of the condition's measurements."""
    acute = entry.course == "acute"
    if acute and not visits:
        return [Readings(m, [], False) for m in entry.measurements]

    async def one(m: Measurement) -> Readings:
        params = [("code", f"{LOINC}|{m.loinc}"), ("_sort", "-date"),
                  ("_count", str(ACUTE_READINGS if acute else CHRONIC_READINGS))]
        if acute:
            params.append(("encounter", ",".join(f"Encounter/{v}" for v in visits)))
        observations, more = await hapi.search("Observation", params)
        return Readings(m, observations, more)

    return list(await asyncio.gather(*(one(m) for m in entry.measurements)))


async def _visits(hapi: Hapi, code: str, episodes: list[dict]) -> list[str]:
    """IDs of a condition's own visits: where each episode was diagnosed, and the newest visits
    whose reason is the condition."""
    diagnosed = [_reference_id(c["encounter"]["reference"]) for c in episodes
                 if (c.get("encounter") or {}).get("reference")]
    for_it, _ = await hapi.search("Encounter", [("reason-code", code), ("_sort", "-date"),
                                                ("_count", str(ACUTE_VISITS))])
    return list(dict.fromkeys(diagnosed + [e["id"] for e in for_it]))


# ---------- what the model reads ----------

HEADER = ("Tests usually used to track a condition, from MAP's condition lookup (general guidance "
          "written with an LLM's help, not this patient's care plan or a doctor's order), with this "
          "patient's readings, newest first.")


def _reading_line(observation: dict) -> str:
    if observation.get("component"):
        value = "; ".join(f"{cc_text(c.get('code'))}: {value_text(c)}" for c in observation["component"])
    else:
        value = value_text(observation)
    return f"  {get_date(observation) or 'no date'}: {value} [Observation/{observation['id']}]"


def _condition_line(name: str, episodes: list[dict]) -> str:
    newest = max(episodes, key=lambda c: c.get("onsetDateTime", ""))
    status = cc_text(newest.get("clinicalStatus")) or "status unknown"
    first = min((c.get("onsetDateTime", "")[:10] for c in episodes if c.get("onsetDateTime")), default="")
    since = f", first noted {first}" if first else ""
    count = f", {len(episodes)} episodes" if len(episodes) > 1 else ""
    ids = ", ".join(f"Condition/{c['id']}" for c in sorted(
        episodes, key=lambda c: c.get("onsetDateTime", ""), reverse=True)[:5])
    return f"{name}: {status}{since}{count} [{ids}]."


def _section(name: str, episodes: list[dict], entry: LookupEntry | None,
             readings: list[Readings], visits: int | None) -> tuple[str, int]:
    """One condition's part of the answer, and how many readings it shows."""
    lines = [_condition_line(name, episodes)]
    if entry is None:
        lines.append("MAP's condition lookup has no entry for this condition (it covers the conditions "
                     "in our Synthea data).")
        return "\n".join(lines), 0
    if not entry.measurements:
        lines.append("No tests are listed for this condition in MAP's condition lookup.")
        return "\n".join(lines), 0
    if entry.course == "acute":
        lines.append(f"Short-term (acute) condition: only readings taken at its own visits ({visits} found).")
    else:
        lines.append("Long-term (chronic) condition: readings from the whole record.")
    missing, shown = [], 0
    for r in readings:
        m = r.measurement
        if not r.observations:
            missing.append(m.name)
            continue
        source = "" if m.source == "llm" else f" (source: {m.source})"
        lines.append(f"- {m.name}: {PRIORITY_TEXT.get(m.priority, 'secondary')}, "
                     f"{ROLE_TEXT.get(m.role, m.role)}{source}")
        lines += [_reading_line(o) for o in r.observations]
        shown += len(r.observations)
        if r.more:
            lines.append(f"  (older readings exist: query_patient_fhir with code={LOINC}|{m.loinc} "
                         "lists them)")
    if missing:
        lines.append("Also usually used for this condition, with no readings here: " + "; ".join(missing) + ".")
    return "\n".join(lines), shown


@dataclass(frozen=True)
class LookupResult:
    text: str          # what the model reads
    matched: int       # conditions matched (0 when none, or too many to pick)
    readings: int      # readings shown
    # The codes of the conditions shown and of the tests with readings, as (system|code, name), for
    # the MedlinePlus pages the tool adds (agent/medlineplus.py RecordPages)
    codes: tuple[tuple[str, str], ...] = ()


async def find(condition: str, patient_id: str, base_url: str) -> LookupResult:
    """The answer of the find_condition_measurements tool. Raises HapiError when HAPI fails."""
    async with httpx.AsyncClient() as client:
        hapi = Hapi(client, base_url, patient_id, asyncio.Semaphore(CONCURRENT_SEARCHES))
        conditions, partial = await hapi.search("Condition", [("_count", str(CONDITIONS_PAGE))])
        by_code: dict[str, list[dict]] = {}
        for c in conditions:
            by_code.setdefault(_code(c), []).append(c)
        names = {code: cc_text(episodes[0].get("code")) or code for code, episodes in by_code.items()}
        found = [code for code, name in names.items() if matches(condition, code, name)]
        checked = f" (only the first {CONDITIONS_PAGE} conditions were checked)" if partial else ""

        if not found:
            listed = sorted(name for code, name in names.items()
                            if code in lookup() and lookup()[code].measurements)
            text = f"No condition matching '{condition}' in this patient's record{checked}."
            if listed:
                text += (" Conditions in the record with tests listed (call again with one of these names): "
                         + "; ".join(listed) + ".")
            return LookupResult(text, 0, 0)
        if len(found) > MAX_MATCHES:
            return LookupResult(f"Several of this patient's conditions match '{condition}': "
                                + "; ".join(sorted(names[c] for c in found))
                                + ". Call again with the one the question is about.", 0, 0)

        async def gather_one(code: str) -> tuple[str, int, list[tuple[str, str]]]:
            entry = lookup().get(code)
            if entry is None or not entry.measurements:
                return (*_section(names[code], by_code[code], entry, [], None), [])
            visits = await _visits(hapi, code, by_code[code]) if entry.course == "acute" else []
            readings = await _readings(hapi, entry, visits)
            tests = [(f"{LOINC}|{r.measurement.loinc}", r.measurement.name) for r in readings if r.observations]
            return (*_section(names[code], by_code[code], entry, readings, len(visits)), tests)

        sections = await asyncio.gather(*(gather_one(code) for code in found))
    text = "\n\n".join([HEADER + checked, *(s for s, _, _ in sections)])
    codes = [(f"{_system(by_code[code][0], code)}|{code}", names[code]) for code in found]
    codes += [t for _, _, tests in sections for t in tests]
    return LookupResult(text, len(found), sum(n for _, n, _ in sections), tuple(codes))
