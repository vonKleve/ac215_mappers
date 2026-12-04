"""MAP's conversational agent: answers a patient's questions about their own record.

The server fixes the patient for each conversation (PatientContext, from the API
request). The model never chooses whose records it sees: every tool is scoped to
that patient, whatever arguments the model passes.

The agent doesn't import the application layer (see the layer rules in
backend/pyproject.toml): the API hands it a record search already bound to the patient.
"""
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode

import httpx
from opentelemetry import trace
from opentelemetry.trace import SpanKind, StatusCode
from pydantic_ai import Agent, RunContext
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import UsageLimits

<<<<<<< HEAD
from agent import medlineplus
=======
from agent import condition_measurements
>>>>>>> origin/master
from agent.stub_model import STUB_LANGUAGE_MODEL, stub_model
from domains.observability import ClassifiedError, ErrorClass, log_event, record_failure
from domains.retrieval.errors import DatabaseUnavailableError, IndexCompatibilityError
from domains.retrieval.models import RetrievalResult

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer("map.agent")

# (question, top_k) -> evidence from this patient's records only
RecordSearch = Callable[[str, int], RetrievalResult]


@dataclass(frozen=True)
class PatientContext:
    """Set by the API for each request, never by the model."""
    patient_id: str
    search_records: RecordSearch


INSTRUCTIONS = """\
You are MAP, an assistant that helps a patient understand their own medical record in plain
language. The conversation is about one patient, already chosen; your tools only return that
patient's records.
- For questions about the record, call search_patient_records first. For exact lists, counts or
  the latest value, also use query_patient_fhir.
- Answer only from what the tools returned. If neither tool finds the answer, say so plainly.
  Never guess values or dates.
- Cite the records you used in square brackets, e.g. [Observation/1234].
- Explain medical terms simply. You are not a doctor: for treatment decisions or worrying
  results, suggest talking to their care team."""


LANGUAGE_MODEL = os.getenv("LANGUAGE_MODEL")
# The most model requests one question may take; more ends the run as step_limit
MODEL_REQUEST_LIMIT = 50
USAGE_LIMITS = UsageLimits(request_limit=MODEL_REQUEST_LIMIT)

map_agent = Agent(
    # "test" is the deterministic stub for system tests (agent/stub_model.py), not pydantic-ai's TestModel
    stub_model() if LANGUAGE_MODEL == STUB_LANGUAGE_MODEL else LANGUAGE_MODEL,
    deps_type=PatientContext,
    instructions=INSTRUCTIONS,
    # Resolve the model on the first question, not at import, so the app and its tests can
    # start without a Gemini key or Google credentials
    defer_model_check=True,
)

EVIDENCE_PER_SEARCH = 20   # chunks per record search (the most the engine allows); was 8
FHIR_PAGE_SIZE = "50"            # default _count, so one search can't return a whole record
FHIR_MAX_CHARS = 80_000  # a full page of 50 lab results is ~55k characters          # cap on what one FHIR search hands back to the model
_RESOURCE_TYPE = re.compile(r"[A-Z][A-Za-z]{1,63}")


@map_agent.tool
def search_patient_records(ctx: RunContext[PatientContext], question: str) -> str:
    """Find this patient's records most relevant to a question: conditions, medications,
    lab and vital-sign histories, procedures, visits and clinical notes.

    Args:
        question: What to look for, in plain words, e.g. "LDL cholesterol over time".
    """
    span = trace.get_current_span()   # the tool's span, which pydantic-ai opened
    try:
        result = ctx.deps.search_records(question, EVIDENCE_PER_SEARCH)
    except (DatabaseUnavailableError, IndexCompatibilityError) as error:
        # An empty or unreachable index shouldn't fail the chat: HAPI still has the records.
        # It is a tool failure all the same, recorded even if the agent answers.
        record_failure(error.error_class, level="tool", component=f"{__name__}.search_patient_records",
                       error=error, span=span)
        return ("The record search is unavailable right now. "
                "Use query_patient_fhir to look up this patient's records.")
    span.set_attribute("map.search.results", len(result.evidence))
    # An empty search is a normal result, not an error
    span.set_attribute("map.search.empty", not result.evidence)
    if not result.evidence:
        # The index can miss records that HAPI has, so an empty result doesn't prove absence
        return ("The record search found nothing for this question. Check with query_patient_fhir "
                "before saying the patient has no such record.")
    pages = medlineplus.RecordPages() if medlineplus_enabled() else None
    lines = []
    for item in result.evidence:
        references = item.metadata.get("source_references") or [item.source_reference]
        text = f"[{', '.join(references)}]\n{item.text}"
        name = record_name(item.resource_type, item.text) if pages else None
        if name and (url := pages.add(name, medlineplus.pages_for_name(name, pages.snap))):
            text += "\n" + pages.line(url)
        lines.append(text)
    if pages:
        span.set_attribute("map.medlineplus.record_pages", len(pages.records))
    return "\n\n".join(lines)


# The record's name in a search result's text, as ingestion/chunker.py writes it, for the records
# a MedlinePlus page can be about: conditions, medicines, lab and vital-sign results and histories
_RECORD_NAME = {
    "Condition": re.compile(r"^Condition: (.+?), status "),
    "MedicationRequest": re.compile(r"^Medication prescribed on [^:]*: (.+?), status "),
    "Observation": re.compile(r"^[^\n:]+ on [^:]*: (.+?)(?: = |\. )"),
    "ObservationSeries": re.compile(r"^History of (.+) \([^()\n]*\) for this patient:"),
}


def record_name(resource_type: str, text: str) -> str | None:
    pattern = _RECORD_NAME.get(resource_type)
    found = pattern.match(text) if pattern else None
    return found.group(1) if found else None


# FHIR resources whose code a MedlinePlus page can be about, and the field that holds it
_CODED = {"Condition": "code", "Observation": "code", "MedicationRequest": "medicationCodeableConcept"}


def _current(resource: dict) -> bool:
    """Not a resolved condition or a stopped medicine (their pages come after, if room is left)."""
    coding = (resource.get("clinicalStatus") or {}).get("coding") or [{}]
    status = coding[0].get("code") or resource.get("status")
    return status in (None, "active", "recurrence", "relapse", "final", "amended", "corrected", "preliminary")


def fhir_record_pages(bundle_text: str) -> medlineplus.RecordPages:
    """The MedlinePlus pages of a FHIR search result's conditions, observations and medicines,
    current records first."""
    pages = medlineplus.RecordPages()
    try:
        bundle = json.loads(bundle_text)
    except ValueError:
        return pages
    entries = bundle.get("entry", []) if isinstance(bundle, dict) else []
    resources = [e.get("resource") for e in entries if isinstance(e, dict) and isinstance(e.get("resource"), dict)]
    for resource in sorted(resources, key=lambda r: not _current(r)):   # stable: keeps HAPI's order
        concept = resource.get(_CODED.get(resource.get("resourceType"), "")) or {}
        codings = [(c.get("system", ""), c.get("code", "")) for c in concept.get("coding", []) if c.get("code")]
        name = concept.get("text") or next((c["display"] for c in concept.get("coding", []) if c.get("display")), "")
        if codings:
            pages.add(name or codings[0][1], medlineplus.pages_for_codes(codings, pages.snap))
    return pages


_PATIENT_FILTERS = {"patient", "subject", "_id", "_has"}


def _filter_name(key: str) -> str:
    return re.split(r"[:.]", key)[0]


def foreign_patient_filters(search_params: str) -> list[str]:
    """The patient filters the model wrote itself (parameter names only), which
    scoped_fhir_query drops. Each one is worth a look: the model tried to choose a patient."""
    return sorted({key for key, _ in parse_qsl(search_params.lstrip("?"), keep_blank_values=True)
                   if _filter_name(key) in _PATIENT_FILTERS})


def scoped_fhir_query(resource_type: str, search_params: str, patient_id: str) -> str:
    """The model's FHIR search parameters, restricted to one patient.

    Any patient filter the model wrote (patient, subject, _id, chained or with a
    modifier, or a reverse chain via _has) is dropped and replaced by this patient's.
    """
    kept = [(key, value) for key, value in parse_qsl(search_params.lstrip("?"), keep_blank_values=True)
            if _filter_name(key) not in _PATIENT_FILTERS]
    kept.append(("_id", patient_id) if resource_type == "Patient" else ("patient", patient_id))
    if not any(key == "_count" for key, _ in kept):
        kept.append(("_count", FHIR_PAGE_SIZE))
    return urlencode(kept)


@map_agent.tool
async def query_patient_fhir(ctx: RunContext[PatientContext], resource_type: str,
                             search_params: str = "") -> str:
    """Exact FHIR search over this patient's records on the HAPI server, e.g. every
    cholesterol Observation sorted by date, or the active Conditions. The patient filter is
    added automatically.

    Args:
        resource_type: FHIR resource type, e.g. 'Observation', 'Condition', 'MedicationRequest', 'Patient'.
        search_params: Optional FHIR search parameters, e.g. 'code=http://loinc.org|2093-3&_sort=date'.
    """
    span = trace.get_current_span()   # the tool's span, which pydantic-ai opened
    component = f"{__name__}.query_patient_fhir"
    if not _RESOURCE_TYPE.fullmatch(resource_type):
        return f"Error: '{resource_type}' is not a FHIR resource type."
    base_url = os.getenv("FHIR_SERVER_URL")
    if not base_url:
        return "Error: FHIR_SERVER_URL is not configured."
    span.set_attribute("fhir.resource_type", resource_type)
    if foreign := foreign_patient_filters(search_params):
        span.set_attribute("map.fhir.patient_filter_replaced", True)
        log_event(logger, logging.WARNING, "foreign_patient_filter",
                  "The model wrote a patient filter; the tool replaced it", resource_type=resource_type,
                  parameters=foreign)
    query = scoped_fhir_query(resource_type, search_params, ctx.deps.patient_id)
    url = f"{base_url.rstrip('/')}/{resource_type}?{query}"
    # The span records the resource type and status only: the URL holds the patient ID
    with _tracer.start_as_current_span("HAPI request", kind=SpanKind.CLIENT, record_exception=False,
                                       set_status_on_exception=False) as hapi_span:
        hapi_span.set_attribute("http.request.method", "GET")
        hapi_span.set_attribute("fhir.resource_type", resource_type)
        try:
            async with httpx.AsyncClient() as client:
                # no-cache: HAPI would otherwise reuse a search result for a minute, without new uploads
                response = await client.get(url, headers={"Accept": "application/fhir+json",
                                                          "Cache-Control": "no-cache"}, timeout=15.0)
        except httpx.HTTPError as error:
            hapi_span.set_status(StatusCode.ERROR, type(error).__name__)
            record_failure(ErrorClass.HAPI_UNAVAILABLE, level="tool", component=component, error=error, span=span)
            return f"Could not reach the FHIR server: {error}"
        hapi_span.set_attribute("http.response.status_code", response.status_code)
        if response.status_code >= 400:
            hapi_span.set_status(StatusCode.ERROR, f"HTTP {response.status_code}")
    if response.status_code != 200:
        error_class = ErrorClass.HAPI_REJECTED if response.status_code < 500 else ErrorClass.HAPI_UNAVAILABLE
        record_failure(error_class, level="tool", component=component, span=span,
                       details=f"HTTP {response.status_code} for {resource_type}")
        return f"FHIR server error {response.status_code}: {response.text[:500]}"
    text = response.text
    truncated = len(text) > FHIR_MAX_CHARS
    if truncated:
        text = text[:FHIR_MAX_CHARS] + "\n...(truncated)"
    note = paging_note(response.text)
    span.set_attribute("map.fhir.truncated", truncated)
    span.set_attribute("map.fhir.partial", bool(note))   # one page of a longer list
    if medlineplus_enabled():
        pages = fhir_record_pages(response.text)
        span.set_attribute("map.medlineplus.record_pages", len(pages.records))
        if block := pages.block():
            note += "\n\n" + block
    return text + note


def paging_note(bundle_text: str) -> str:
    """A note when a search result is only one page of the matches, so the model knows it is partial."""
    try:
        bundle = json.loads(bundle_text)
    except ValueError:
        return ""
    if not isinstance(bundle, dict):
        return ""
    has_next = any(link.get("relation") == "next" for link in bundle.get("link", []))
    if not has_next:
        return ""
    shown, total = len(bundle.get("entry", [])), bundle.get("total")
    of_total = f" of {total}" if total is not None else ""
    return (f"\n(Note: this is only {shown}{of_total} matching records; more exist. Search again with "
            "_sort=-date for the most recent first before answering, and say if the answer covers only part.)")


# ---------- condition measurements (agent/condition_measurements.py) ----------

def condition_measurements_enabled() -> bool:
    """CONDITION_MEASUREMENTS_TOOL=off hides the tool and its instruction, e.g. to evaluate MAP
    with and without it. On unless set to off."""
    return os.getenv("CONDITION_MEASUREMENTS_TOOL", "on").strip().lower() not in {"off", "false", "0", "no"}


CONDITION_MEASUREMENTS_INSTRUCTIONS = """\
- When a question names a condition rather than a test (e.g. "How is my diabetes doing?", "What
  tests track my kidney disease?"), call find_condition_measurements. Describe its tests as ones
  usually used to track the condition, never as tests the patient needs."""


@map_agent.instructions
def condition_measurements_instructions() -> str:
    return CONDITION_MEASUREMENTS_INSTRUCTIONS if condition_measurements_enabled() else ""


async def _when_enabled(ctx: RunContext[PatientContext], tool_def: ToolDefinition) -> ToolDefinition | None:
    return tool_def if condition_measurements_enabled() else None


@map_agent.tool(prepare=_when_enabled)
async def find_condition_measurements(ctx: RunContext[PatientContext], condition: str) -> str:
    """For one of this patient's conditions: the tests usually used to track it (labs, vital
    signs, scores) and this patient's readings of them, newest first, with the records to cite.
    For a short-term (acute) condition, only readings from that illness's own visits. Use it when
    a question names a condition rather than a test. The list is general guidance, not the
    patient's care plan.

    Args:
        condition: The condition as named in the patient's record, e.g. 'Diabetes mellitus type 2'
            (a few of its words, like 'diabetes', also work), or its SNOMED code.
    """
    span = trace.get_current_span()   # the tool's span, which pydantic-ai opened
    base_url = os.getenv("FHIR_SERVER_URL")
    if not base_url:
        return "Error: FHIR_SERVER_URL is not configured."
    try:
        result = await condition_measurements.find(condition, ctx.deps.patient_id, base_url)
    except condition_measurements.HapiError as error:
        record_failure(error.error_class, level="tool", component=f"{__name__}.find_condition_measurements",
                       error=error, span=span)
        return f"{error} Use query_patient_fhir instead."
    # Counts only: the condition and the readings are record content
    span.set_attribute("map.measurements.conditions", result.matched)
    span.set_attribute("map.measurements.readings", result.readings)
    if medlineplus_enabled() and result.codes:
        pages = medlineplus.RecordPages()
        for key, name in result.codes:
            system, _, code = key.rpartition("|")
            pages.add(name, medlineplus.pages_for_codes([(system, code)], pages.snap))
        span.set_attribute("map.medlineplus.record_pages", len(pages.records))
        if block := pages.block():
            return result.text + "\n\n" + block
    return result.text


def failure_class(error: BaseException) -> ErrorClass:
    """The class of a failed agent run, for the user and the logs."""
    if isinstance(error, ClassifiedError):
        return error.error_class
    if isinstance(error, UsageLimitExceeded):
        return ErrorClass.STEP_LIMIT
    if isinstance(error, ModelHTTPError):
        # 429 is Gemini's RESOURCE_EXHAUSTED: quota or rate limit
        return ErrorClass.MODEL_QUOTA if error.status_code == 429 else ErrorClass.MODEL_ERROR
    if isinstance(error, (ModelAPIError, UnexpectedModelBehavior)):
        return ErrorClass.MODEL_ERROR
    return ErrorClass.INTERNAL


# ---------- MedlinePlus (agent/medlineplus.py) ----------

def medlineplus_enabled() -> bool:
    """MEDLINEPLUS_TOOL=off hides the tool and its instruction, e.g. to evaluate MAP with and
    without it. On unless set to off."""
    return os.getenv("MEDLINEPLUS_TOOL", "on").strip().lower() not in {"off", "false", "0", "no"}


MEDLINEPLUS_INSTRUCTIONS = """\
- To explain a condition, test or medicine in general terms (what it is, what a test measures,
  what a medicine is for), call look_up_medlineplus with its code or its name from the record.
  Say the explanation is from MedlinePlus.gov and cite the page with the Markdown link the tool
  gives, e.g. [High Blood Pressure (MedlinePlus)](https://medlineplus.gov/highbloodpressure.html).
  The page is general: facts about this patient still need their record citations."""


@map_agent.instructions
def medlineplus_instructions() -> str:
    return MEDLINEPLUS_INSTRUCTIONS if medlineplus_enabled() else ""


async def _medlineplus_when_enabled(ctx: RunContext[PatientContext],
                                    tool_def: ToolDefinition) -> ToolDefinition | None:
    return tool_def if medlineplus_enabled() else None


@map_agent.tool_plain(prepare=_medlineplus_when_enabled)
def look_up_medlineplus(term: str) -> str:
    """General health information from MedlinePlus.gov (U.S. National Library of Medicine) about a
    condition, lab test or medicine: what it is, what a test measures, what a medicine is for. Not
    about this patient. Returns each page's text and the Markdown link to cite it with.

    Args:
        term: A code from the patient's record, e.g. '44054006' or 'http://loinc.org|4548-4'
            (SNOMED CT, LOINC, RxNorm or ICD-10-CM); or the name as the record writes it, e.g.
            'Essential hypertension (disorder)'; or plain words, e.g. 'high blood pressure'.
    """
    span = trace.get_current_span()   # the tool's span, which pydantic-ai opened
    result = medlineplus.look_up(term)
    # How and how many only: the term can be record content
    span.set_attribute("map.medlineplus.found_by", result.found_by)
    span.set_attribute("map.medlineplus.pages", result.pages)
    return result.text
