"""The MedlinePlus tool: general health information from a saved MedlinePlus snapshot, found by a
code from the record or by words, cited with a Markdown link; and the MedlinePlus lines the record
tools add after records that have a page. A small snapshot written here checks the lookup rules; the
real one (agent/medlineplus_snapshot.json) is checked for what its docs say."""
import asyncio
import importlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.test import TestModel

from agent import condition_measurements as cm
from agent import medlineplus as mp
from agent.map_agent import (
    PatientContext, find_condition_measurements, look_up_medlineplus, map_agent, query_patient_fhir,
    record_name, search_patient_records,
)
from domains.retrieval.models import EvidenceItem, QueryMetadata, RetrievalResult

# agent/__init__.py exports the Agent object under the module's own name, so get the module itself
map_agent_module = importlib.import_module("agent.map_agent")

HBP = "https://medlineplus.gov/highbloodpressure.html"
HBP_GENETICS = "https://medlineplus.gov/genetics/condition/hypertension"
A1C_TEST = "https://medlineplus.gov/lab-tests/hemoglobin-a1c-hba1c-test"
A1C_NIDDK = "https://www.niddk.nih.gov/health-information/diagnostic-tests/a1c-test"
LISINOPRIL = "https://medlineplus.gov/druginfo/meds/a692051.html"
MARROW = "https://medlineplus.gov/bonemarrowtests.html"
LONG = "https://medlineplus.gov/longtopic.html"

LONG_TEXT = "\n\n".join(f"Paragraph {i}. " + "word " * 60 for i in range(30))


def page(title: str, kind: str, text: str, site: str = "MedlinePlus.gov", also_called: tuple = ()) -> dict:
    return {"title": title, "kind": kind, "site": site, "text": text, "also_called": list(also_called),
            "see_also": []}


SNAPSHOT = {
    "meta": {"topics_file": "mplus_topics_2026-12-01.xml", "connect_run": "connect-2026-12-02"},
    "pages": {
        HBP: page("High Blood Pressure", "health topic", "## What is blood pressure?\n\nThe force of your blood.",
                  also_called=("Hypertension", "HBP")),
        HBP_GENETICS: page("Hypertension", "genetics", "Hypertension is abnormally high blood pressure."),
        A1C_TEST: page("Hemoglobin A1C (HbA1c) Test", "lab test",
                       "## What is a hemoglobin A1C test?\n\nA blood test of your average blood sugar.\n\n"
                       "## What happens during an A1C test?\n\nA needle in your arm.\n\n"
                       "## What do the results mean?\n\nA higher A1C means higher blood sugar."),
        A1C_NIDDK: page("The A1C Test & Diabetes", "other site", "Learn about the A1C test.", site="niddk.nih.gov"),
        LISINOPRIL: page("Lisinopril", "drug", "Lisinopril is used to treat high blood pressure."),
        MARROW: page("Bone [Marrow] Tests", "health topic", "Tests of the marrow."),
        LONG: page("Long Topic", "health topic", LONG_TEXT),
    },
    "codes": {
        "SNOMED CT|59621000": {"name": "Essential hypertension (disorder)", "via": "connect",
                               "pages": [HBP, HBP_GENETICS]},
        "LOINC|4548-4": {"name": "Hemoglobin A1c/Hemoglobin.total in Blood", "via": "connect",
                         "pages": [A1C_TEST, A1C_NIDDK]},
        "RxNorm|314076": {"name": "lisinopril 10 MG Oral Tablet", "via": "connect", "pages": [LISINOPRIL, HBP]},
        # The same number in two systems
        "SNOMED CT|111": {"name": "Some disorder (disorder)", "via": "name", "pages": [HBP]},
        "RxNorm|111": {"name": "some drug 5 MG Oral Tablet", "via": "connect", "pages": [LISINOPRIL]},
    },
}


@pytest.fixture
def snap(tmp_path: Path) -> mp.Snapshot:
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(SNAPSHOT), encoding="utf-8")
    return mp.load_snapshot(path)


def cited(text: str) -> list[str]:
    """The URLs of the "Cite as" links, in order."""
    return re.findall(r"^Cite as: \[.*\]\((\S+)\)$", text, flags=re.MULTILINE)


# ---------- finding pages ----------

@pytest.mark.parametrize("term", ["59621000", "http://snomed.info/sct|59621000", "SNOMED CT|59621000",
                                  " sct|59621000 "])
def test_a_code_finds_its_linked_pages_most_specific_first(snap: mp.Snapshot, term: str) -> None:
    result = mp.look_up(term, snap)
    assert result.found_by == "code" and result.pages == 2
    assert cited(result.text) == [HBP, HBP_GENETICS]
    assert "SNOMED CT 59621000 (Essential hypertension (disorder))" in result.text


def test_a_lab_code_finds_the_test_page_and_other_sites_pages(snap: mp.Snapshot) -> None:
    result = mp.look_up("http://loinc.org|4548-4", snap)
    assert cited(result.text) == [A1C_TEST, A1C_NIDDK]
    assert "[The A1C Test & Diabetes (niddk.nih.gov)]" in result.text


def test_a_bare_number_in_two_systems_finds_both_codes_pages(snap: mp.Snapshot) -> None:
    result = mp.look_up("111", snap)
    assert result.found_by == "code"
    assert cited(result.text) == [HBP, LISINOPRIL]


@pytest.mark.parametrize("term", ["LOINC|99999-9", "99999999"])
def test_an_unknown_code_asks_for_a_name(snap: mp.Snapshot, term: str) -> None:
    result = mp.look_up(term, snap)
    assert (result.found_by, result.pages) == ("none", 0)
    assert f"no page is linked to the code {term}" in result.text and "name" in result.text


@pytest.mark.parametrize("term", ["Essential hypertension (disorder)", "essential hypertension",
                                  "Essential hypertensions"])
def test_a_name_from_the_record_finds_that_codes_pages(snap: mp.Snapshot, term: str) -> None:
    result = mp.look_up(term, snap)
    assert result.found_by == "record name"
    assert cited(result.text) == [HBP, HBP_GENETICS]


def test_a_page_name_finds_the_page_health_topic_first(snap: mp.Snapshot) -> None:
    # "Hypertension" is the genetics page's title and the health topic's "also called" name
    result = mp.look_up("hypertension", snap)
    assert result.found_by == "page name"
    assert cited(result.text) == [HBP]
    assert "Other pages that may fit (call again with the title to read one): Hypertension." in result.text


def test_a_code_like_word_falls_back_to_words(snap: mp.Snapshot) -> None:
    # "HBP" is shaped like no code, "A1C" is: neither is a code here
    assert cited(mp.look_up("HBP", snap).text) == [HBP]
    assert mp.look_up("A1C", snap).found_by in {"page name", "words"}


def test_other_words_find_the_closest_page_and_say_to_check_it(snap: mp.Snapshot) -> None:
    result = mp.look_up("my blood pressure readings", snap)
    assert result.found_by == "words"
    assert cited(result.text)[0] == HBP
    assert "check that it fits" in result.text


@pytest.mark.parametrize("term", ["blood test 9", "what does it mean", "xyzzy", ""])
def test_common_words_or_numbers_alone_find_nothing(snap: mp.Snapshot, term: str) -> None:
    result = mp.look_up(term, snap)
    assert (result.found_by, result.pages) == ("none", 0)
    assert result.text.startswith("MedlinePlus (saved 2026-12-01): no ")


# ---------- what the model reads ----------

def test_the_answer_says_where_the_information_is_from_and_who_it_is_about(snap: mp.Snapshot) -> None:
    text = mp.look_up("59621000", snap).text
    assert text.startswith("MedlinePlus.gov (U.S. National Library of Medicine), saved 2026-12-01: general "
                           "health information, not about this patient.")
    assert "Also called: Hypertension, HBP" in text


def test_a_page_is_cited_with_a_markdown_link_naming_its_source(snap: mp.Snapshot) -> None:
    assert mp.citation(snap.pages[HBP]) == f"[High Blood Pressure (MedlinePlus)]({HBP})"
    assert mp.citation(snap.pages[A1C_NIDDK]) == f"[The A1C Test & Diabetes (niddk.nih.gov)]({A1C_NIDDK})"
    # Square brackets in a title would break the link
    assert mp.citation(snap.pages[MARROW]) == f"[Bone (Marrow) Tests (MedlinePlus)]({MARROW})"
    # "PT/INR" would read as a record citation (Type/id)
    inr = mp.Page("https://medlineplus.gov/lab-tests/prothrombin-time-test-and-inr-ptinr",
                  "Prothrombin Time Test and INR (PT/INR)", "lab test", "MedlinePlus.gov", "text")
    assert mp.citation(inr).startswith("[Prothrombin Time Test and INR (PT / INR) (MedlinePlus)](")


def test_a_lab_test_page_leaves_out_the_test_visit_sections(snap: mp.Snapshot) -> None:
    text = mp.excerpt(snap.pages[A1C_TEST], 4_000)
    assert "## What do the results mean?" in text and "average blood sugar" in text
    assert "What happens during" not in text and "needle" not in text


def test_a_long_page_is_cut_at_a_paragraph(snap: mp.Snapshot) -> None:
    text = mp.excerpt(snap.pages[LONG], 1_000)
    assert len(text) <= 1_000 + len("\n(Shortened: the rest is on the page.)")
    assert text.endswith("word\n(Shortened: the rest is on the page.)")


def test_drug_pages_name_their_source(snap: mp.Snapshot) -> None:
    text = mp.look_up("RxNorm|314076", snap).text
    assert "Lisinopril (MedlinePlus drug information (AHFS, American Society of Health-System Pharmacists))" in text
    assert cited(text) == [LISINOPRIL, HBP]


# ---------- the real snapshot ----------

def test_the_snapshot_file_holds_what_its_docs_say() -> None:
    data = json.loads(mp.SNAPSHOT_FILE.read_text(encoding="utf-8"))
    assert data["meta"]["topics_file"] == "mplus_topics_2026-12-01.xml"
    assert data["meta"]["connect_run"] == "connect-2026-12-02"
    pages = data["pages"]
    kinds = {p["kind"] for p in pages.values()}
    assert kinds == {"health topic", "lab test", "drug", "genetics", "other site"}
    assert sum(p["kind"] == "health topic" for p in pages.values()) == 1017   # every English topic
    assert all(url.startswith("https://") and "utm_" not in url and p["text"] for url, p in pages.items())
    links = data["codes"]
    assert {link["via"] for link in links.values()} == {"connect", "name", "override"}
    assert all(link["pages"] and set(link["pages"]) <= pages.keys() for link in links.values())
    # A reviewed fix (medlineplus/page-overrides.csv): Synthea labels this hydrocodone code captopril
    assert links["RxNorm|833036"]["pages"] == ["https://medlineplus.gov/bloodpressuremedicines.html"]


@pytest.mark.parametrize(("term", "first_page"), [
    ("59621000", HBP),
    ("http://loinc.org|4548-4", A1C_TEST),
    ("Viral sinusitis (disorder)", "https://medlineplus.gov/sinusitis.html"),
    ("A1C", "https://medlineplus.gov/a1c.html"),
    ("PHQ-9", "https://medlineplus.gov/lab-tests/depression-screening"),
    ("Proteinuria due to type 2 diabetes mellitus (disorder)", "https://medlineplus.gov/diabetesandkidneydisease.html"),
])
def test_the_real_snapshot_answers_common_lookups(term: str, first_page: str) -> None:
    result = mp.look_up(term)
    assert cited(result.text)[0] == first_page
    assert len(result.text) < 12_000   # three pages at most, the first one capped


# ---------- the agent ----------

def test_the_tool_returns_the_lookup(snap: mp.Snapshot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mp, "snapshot", lambda: snap)
    assert cited(look_up_medlineplus("59621000")) == [HBP, HBP_GENETICS]


def test_the_agent_offers_the_tool_and_reads_its_answer(snap: mp.Snapshot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEDLINEPLUS_TOOL", raising=False)
    monkeypatch.setattr(mp, "snapshot", lambda: snap)
    model = TestModel(call_tools=["look_up_medlineplus"])
    deps = PatientContext("patient-a", search_records=lambda question, top_k: None)
    with map_agent.override(model=model):
        result = map_agent.run_sync("What is high blood pressure?", deps=deps)
    returns = [part for message in result.all_messages() for part in message.parts
               if isinstance(part, ToolReturnPart) and part.tool_name == "look_up_medlineplus"]
    assert len(returns) == 1 and "MedlinePlus" in str(returns[0].content)


@pytest.mark.parametrize(("setting", "offered"), [(None, True), ("on", True), ("off", False), ("OFF", False)])
def test_the_setting_turns_the_tool_and_its_instruction_on_and_off(
        monkeypatch: pytest.MonkeyPatch, setting: str | None, offered: bool) -> None:
    if setting is None:
        monkeypatch.delenv("MEDLINEPLUS_TOOL", raising=False)
    else:
        monkeypatch.setenv("MEDLINEPLUS_TOOL", setting)
    model = TestModel(call_tools=[])
    deps = PatientContext("patient-a", search_records=lambda question, top_k: None)
    with map_agent.override(model=model):
        result = map_agent.run_sync("What is high blood pressure?", deps=deps)

    tools = [tool.name for tool in model.last_model_request_parameters.function_tools]
    assert ("look_up_medlineplus" in tools) is offered
    assert {"search_patient_records", "query_patient_fhir"} <= set(tools)
    instructions = result.all_messages()[0].instructions or ""
    assert ("look_up_medlineplus" in instructions) is offered


# ---------- the lines the record tools add (approach A) ----------

def test_a_summary_is_the_first_sentences_of_the_first_paragraph(snap: mp.Snapshot) -> None:
    assert mp.summary(snap.pages[HBP]) == "The force of your blood."   # the heading is skipped
    long = mp.summary(snap.pages[LONG], limit=200)
    assert long.startswith("Paragraph 0.") and len(long) <= 200
    lead_in = mp.Page("u", "Teeth", "health topic", "MedlinePlus.gov",
                      "Teeth are hard. There are four parts:\n\n- Enamel")
    assert mp.summary(lead_in) == "Teeth are hard."   # a sentence that only leads into a list is dropped


def test_pages_are_found_by_a_records_codes_or_its_exact_name(snap: mp.Snapshot) -> None:
    assert mp.pages_for_codes([("http://snomed.info/sct", "59621000")], snap) == [HBP, HBP_GENETICS]
    assert mp.pages_for_codes([("LOINC", "4548-4")], snap) == [A1C_TEST, A1C_NIDDK]
    assert mp.pages_for_codes([("http://example.org/local", "59621000"), ("http://loinc.org", "0-0")], snap) == []
    assert mp.pages_for_name("Essential hypertension (disorder)", snap) == [HBP, HBP_GENETICS]
    assert mp.pages_for_name("hypertension", snap) == []   # not the record's name: a record tool doesn't guess


def test_record_pages_name_each_page_once_and_stop_at_the_cap(snap: mp.Snapshot) -> None:
    pages = mp.RecordPages(snap)
    assert pages.add("Essential hypertension (disorder)", [HBP, HBP_GENETICS]) == HBP
    assert pages.add("lisinopril 10 MG Oral Tablet", [LISINOPRIL, HBP]) == LISINOPRIL
    assert pages.add("Hypertensive disorder (disorder)", [HBP]) is None   # already named
    assert pages.add("no page", []) is None
    assert "[High Blood Pressure (MedlinePlus)](https://medlineplus.gov/highbloodpressure.html): " \
           "The force of your blood." in pages.line(HBP)
    block = pages.block()
    assert block.startswith("MedlinePlus pages for these records (general information")
    assert "- Essential hypertension (disorder); Hypertensive disorder (disorder): [High Blood Pressure" in block
    for i in range(mp.RECORD_PAGES):
        pages.add(f"record {i}", [f"https://medlineplus.gov/{i}.html"])
    assert len(pages.records) == mp.RECORD_PAGES


@pytest.mark.parametrize(("resource_type", "text", "name"), [
    ("Condition", "Condition: Essential hypertension (disorder), status active, onset 2015-01-01",
     "Essential hypertension (disorder)"),
    ("MedicationRequest", "Medication prescribed on 2020-01-01: lisinopril 10 MG Oral Tablet, status active",
     "lisinopril 10 MG Oral Tablet"),
    ("Observation", "Laboratory on 2024-01-02: Hemoglobin A1c/Hemoglobin.total in Blood = 6.2 %",
     "Hemoglobin A1c/Hemoglobin.total in Blood"),
    ("Observation", "Vital signs on 2024-01-02: Blood pressure panel. Systolic: 120 mm[Hg]", "Blood pressure panel"),
    ("ObservationSeries", "History of Hemoglobin A1c/Hemoglobin.total in Blood (%) for this patient: 3 readings",
     "Hemoglobin A1c/Hemoglobin.total in Blood"),
    ("Encounter", "Encounter on 2024-01-02: General examination of patient (procedure) (AMB)", None),
])
def test_a_search_results_record_name_is_read_from_its_text(resource_type: str, text: str, name: str | None) -> None:
    assert record_name(resource_type, text) == name


def chunk(resource_type: str, rid: str, text: str) -> EvidenceItem:
    return EvidenceItem(evidence_id=f"ds:unrecorded:{rid}", patient_id="patient-a", resource_type=resource_type,
                        resource_id=rid, chunk_id=rid, text=text, source_reference=f"{resource_type}/{rid}",
                        similarity_score=0.8, dataset_id="ds", index_version="unrecorded", metadata={})


def searching(*items: EvidenceItem):
    metadata = QueryMetadata(patient_id="patient-a", retrieval_count=len(items), dataset_id="ds",
                             index_version="unrecorded", embedding_model_id="m", embedding_revision="r")
    return lambda question, top_k: RetrievalResult(evidence=list(items), query_metadata=metadata)


@pytest.mark.parametrize("setting", ["on", "off"])
def test_search_results_name_a_records_page_right_after_it_once(
        snap: mp.Snapshot, monkeypatch: pytest.MonkeyPatch, setting: str) -> None:
    monkeypatch.setattr(mp, "snapshot", lambda: snap)
    monkeypatch.setenv("MEDLINEPLUS_TOOL", setting)
    search = searching(
        chunk("Condition", "c1", "Condition: Essential hypertension (disorder), status active, onset 2015-01-01"),
        chunk("MedicationRequest", "m1", "Medication prescribed on 2020-01-01: lisinopril 10 MG Oral Tablet, "
                                         "status active"),
        chunk("Condition", "c2", "Condition: Essential hypertension (disorder), status active, onset 2019-01-01"),
        chunk("Condition", "c3", "Condition: Full-time employment (finding), status active, onset 2019-01-01"))
    ctx = SimpleNamespace(deps=PatientContext("patient-a", search_records=search))
    text = search_patient_records(ctx, "my blood pressure")
    if setting == "off":
        assert "MedlinePlus" not in text   # the baseline arm sees the records only
        return
    blocks = text.split("\n\n")
    assert blocks[0].endswith("[High Blood Pressure (MedlinePlus)](https://medlineplus.gov/highbloodpressure.html): "
                              "The force of your blood.")
    assert "[Lisinopril (MedlinePlus)]" in blocks[1]
    assert "MedlinePlus" not in blocks[2] and "MedlinePlus" not in blocks[3]   # named already; no page
    assert "not about this patient" in blocks[0] and "not about this patient" not in blocks[1]   # said once


class FhirReturning:
    """httpx.AsyncClient stand-in that answers every FHIR search with one bundle."""
    def __init__(self, bundle: dict) -> None:
        self.text = json.dumps(bundle)

    def __call__(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        return SimpleNamespace(status_code=200, text=self.text)


def fhir_condition(cid: str, code: str, name: str, status: str) -> dict:
    return {"resource": {"resourceType": "Condition", "id": cid, "clinicalStatus": {"coding": [{"code": status}]},
                         "code": {"coding": [{"system": "http://snomed.info/sct", "code": code, "display": name}]}}}


@pytest.mark.parametrize("setting", ["on", "off"])
def test_fhir_results_end_with_their_records_pages_current_ones_first(
        snap: mp.Snapshot, monkeypatch: pytest.MonkeyPatch, setting: str) -> None:
    monkeypatch.setattr(mp, "snapshot", lambda: snap)
    monkeypatch.setenv("MEDLINEPLUS_TOOL", setting)
    monkeypatch.setenv("FHIR_SERVER_URL", "http://hapi:8080/fhir")
    bundle = {"resourceType": "Bundle", "entry": [
        fhir_condition("c0", "111", "Some disorder (disorder)", "resolved"),
        fhir_condition("c1", "59621000", "Essential hypertension (disorder)", "active"),
        {"resource": {"resourceType": "MedicationRequest", "id": "m1", "status": "active",
                      "medicationCodeableConcept": {"coding": [{"system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                                                                "code": "314076"}], "text": "lisinopril 10 MG"}}}]}
    monkeypatch.setattr(map_agent_module.httpx, "AsyncClient", FhirReturning(bundle))
    ctx = SimpleNamespace(deps=PatientContext("patient-a", search_records=None))
    text = asyncio.run(query_patient_fhir(ctx, "Condition", ""))
    assert text.startswith(json.dumps(bundle))
    if setting == "off":
        assert text == json.dumps(bundle)
        return
    block = text.split("\n\nMedlinePlus pages for these records", 1)[1]
    # the active condition comes first; the resolved one shares its page, so it is listed with it
    assert block.index("Essential hypertension (disorder); Some disorder (disorder): [High Blood Pressure") \
        < block.index("lisinopril 10 MG: [Lisinopril (MedlinePlus)]")


@pytest.mark.parametrize("setting", ["on", "off"])
def test_condition_results_end_with_the_pages_of_the_condition_and_its_tests(
        snap: mp.Snapshot, monkeypatch: pytest.MonkeyPatch, setting: str) -> None:
    monkeypatch.setattr(mp, "snapshot", lambda: snap)
    monkeypatch.setenv("MEDLINEPLUS_TOOL", setting)
    monkeypatch.setenv("FHIR_SERVER_URL", "http://hapi:8080/fhir")

    async def found(condition: str, patient_id: str, base_url: str) -> cm.LookupResult:
        return cm.LookupResult("Diabetes ... readings", 1, 2, (
            ("http://snomed.info/sct|59621000", "Essential hypertension (disorder)"),
            ("http://loinc.org|4548-4", "Hemoglobin A1c/Hemoglobin.total in Blood")))

    monkeypatch.setattr(cm, "find", found)
    ctx = SimpleNamespace(deps=PatientContext("patient-a", search_records=None))
    text = asyncio.run(find_condition_measurements(ctx, "blood pressure"))
    if setting == "off":
        assert text == "Diabetes ... readings"
        return
    assert "- Essential hypertension (disorder): [High Blood Pressure (MedlinePlus)]" in text
    assert "- Hemoglobin A1c/Hemoglobin.total in Blood: [Hemoglobin A1C (HbA1c) Test (MedlinePlus)]" in text


def test_the_real_snapshot_has_pages_for_common_record_names() -> None:
    snap = mp.snapshot()
    for name, title in [("Essential hypertension (disorder)", "High Blood Pressure"),
                        ("Diabetes mellitus type 2 (disorder)", "Diabetes Type 2"),
                        ("lisinopril 10 MG Oral Tablet", "Lisinopril")]:
        assert snap.pages[mp.pages_for_name(name, snap)[0]].title == title
